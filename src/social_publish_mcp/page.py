"""Page: the small browser API every platform driver uses.

It speaks Chrome DevTools Protocol (CDP) through a transport with one method, ``send(method, params)``.
The real transport is the companion extension (chrome.debugger attached to one tab, relayed over a local
WebSocket); tests use a fake. Because input goes through CDP, clicks and typing are *trusted* events
(rich editors like TikTok's and Facebook's accept them) and files are set by path with
DOM.setFileInputFiles (no size limit, no native file dialog).

Selectors: every ``sel`` argument is a JavaScript *expression* that evaluates to an Element (or null), e.g.
``document.querySelector('ytcp-uploads-dialog #next-button')`` or a helper like ``byText('button', 'Post')``.
Plain CSS strings are accepted too and wrapped in document.querySelector(...).
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from pathlib import Path
from typing import Any, Protocol


class Transport(Protocol):
    async def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]: ...


# Injected once per document: small helpers drivers can use inside selector expressions.
HELPERS_JS = r"""
(() => {
  if (window.__sp) return;
  const visible = el => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  window.__sp = {
    visible,
    // first visible element matching css whose text (or aria-label) contains/equals txt
    byText(css, txt, exact = false) {
      for (const el of document.querySelectorAll(css)) {
        const t = norm(el.innerText || el.textContent), a = norm(el.getAttribute('aria-label'));
        if (!visible(el)) continue;
        if (exact ? (t === txt || a === txt) : (t.includes(txt) || a.includes(txt))) return el;
      }
      return null;
    },
    all(css) { return [...document.querySelectorAll(css)].filter(visible); },
  };
})();
"""

_KEYS: dict[str, tuple[str, int]] = {  # key -> (code, windowsVirtualKeyCode)
    "Enter": ("Enter", 13), "Escape": ("Escape", 27), "Backspace": ("Backspace", 8), "Delete": ("Delete", 46),
    "Tab": ("Tab", 9), "ArrowDown": ("ArrowDown", 40), "ArrowUp": ("ArrowUp", 38), "ArrowLeft": ("ArrowLeft", 37),
    "ArrowRight": ("ArrowRight", 39), "Home": ("Home", 36), "End": ("End", 35), "a": ("KeyA", 65), " ": ("Space", 32),
    ".": ("Period", 190), ",": ("Comma", 188), "/": ("Slash", 191), ";": ("Semicolon", 186),
    ":": ("Semicolon", 186), "-": ("Minus", 189), "_": ("Minus", 189), "=": ("Equal", 187), "+": ("Equal", 187),
}
_MODS = {"alt": 1, "ctrl": 2, "meta": 4, "shift": 8}


class PageError(RuntimeError):
    pass


def _sel(sel: str) -> str:
    s = sel.strip()
    if s.startswith(("document.", "__sp.", "window.", "(", "[")) or "=>" in s:
        return s
    return f"document.querySelector({json.dumps(s)})"


class Page:
    def __init__(self, transport: Transport, *, artifacts_dir: Path | None = None) -> None:
        self.t = transport
        self.artifacts_dir = artifacts_dir or Path.cwd()

    # ------------------------------------------------------------ navigation / JS
    async def goto(self, url: str, *, timeout: float = 45) -> None:
        await self.t.send("Page.navigate", {"url": url})
        await asyncio.sleep(0.5)
        await self.wait_for("document.readyState === 'complete'", timeout=timeout, what=f"load {url}")

    async def eval(self, js: str, *, await_promise: bool = True) -> Any:
        """Evaluate an expression in the page (helpers available as __sp) and return its JSON value."""
        await self._helpers()
        r = await self.t.send("Runtime.evaluate", {
            "expression": js, "awaitPromise": await_promise, "returnByValue": True, "userGesture": True})
        if r.get("exceptionDetails"):
            d = r["exceptionDetails"]
            raise PageError((d.get("exception") or {}).get("description") or d.get("text") or "JS error")
        return (r.get("result") or {}).get("value")

    async def wait_for(self, js: str, *, timeout: float = 30, interval: float = 0.4, what: str = "") -> Any:
        """Poll a JS expression until it is truthy; return its value."""
        end = time.monotonic() + timeout
        last_err = ""
        while True:
            try:
                v = await self.eval(js)
                if v:
                    return v
            except PageError as e:
                last_err = str(e)
            if time.monotonic() > end:
                raise PageError(f"timeout after {timeout:.0f}s waiting for {what or js}" + (f" ({last_err})" if last_err else ""))
            await asyncio.sleep(interval)

    async def exists(self, sel: str) -> bool:
        return bool(await self.eval(f"!!({_sel(sel)})"))

    async def wait_el(self, sel: str, *, timeout: float = 30, visible: bool = True) -> None:
        cond = f"(e => e && {'__sp.visible(e)' if visible else 'true'})({_sel(sel)})"
        await self.wait_for(cond, timeout=timeout, what=f"element {sel}")

    # ------------------------------------------------------------ input (trusted, via CDP)
    async def center(self, sel: str) -> tuple[float, float]:
        box = await self.eval(
            f"(e => {{ if (!e) return null; e.scrollIntoView({{block:'center', inline:'center'}});"
            f" const r = e.getBoundingClientRect(); return [r.x + r.width/2, r.y + r.height/2]; }})({_sel(sel)})")
        if not box:
            raise PageError(f"not found: {sel}")
        await asyncio.sleep(0.15)
        return float(box[0]), float(box[1])

    async def click(self, sel: str | None = None, *, xy: tuple[float, float] | None = None, wait: float = 10) -> None:
        if sel is not None:
            await self.wait_el(sel, timeout=wait)
            xy = await self.center(sel)
        if xy is None:
            raise ValueError("click needs sel or xy")
        x, y = xy
        for t in ("mouseMoved", "mousePressed", "mouseReleased"):
            p = {"type": t, "x": x, "y": y}
            if t != "mouseMoved":
                p.update(button="left", clickCount=1)
            await self.t.send("Input.dispatchMouseEvent", p)
        await asyncio.sleep(0.2)

    async def js_click(self, sel: str) -> None:
        """element.click() — for elements that ignore pointer events or sit under overlays."""
        ok = await self.eval(f"(e => {{ if (!e) return false; e.click(); return true; }})({_sel(sel)})")
        if not ok:
            raise PageError(f"not found: {sel}")

    async def focus(self, sel: str) -> None:
        await self.click(sel)

    async def insert_text(self, text: str) -> None:
        """Type text into the focused element as one trusted input (emoji/RTL safe)."""
        await self.t.send("Input.insertText", {"text": text})
        await asyncio.sleep(0.1)

    async def press(self, key: str, *mods: str) -> None:
        code, vk = _KEYS.get(key, (key, 0))
        m = sum(_MODS[x] for x in mods)
        base = {"key": key, "code": code, "windowsVirtualKeyCode": vk, "modifiers": m}
        await self.t.send("Input.dispatchKeyEvent", {"type": "keyDown", **base})
        await self.t.send("Input.dispatchKeyEvent", {"type": "keyUp", **base})
        await asyncio.sleep(0.05)

    async def bring_to_front(self) -> None:
        """Activate this tab. Background tabs pause animations, so animated pickers stay collapsed there."""
        await self.t.send("Page.bringToFront", {})
        await asyncio.sleep(0.3)

    async def type_keys(self, text: str) -> None:
        """Type ASCII text one key event per character — for masked/spinbutton inputs that ignore insertText."""
        for ch in text:
            code = f"Digit{ch}" if ch.isdigit() else f"Key{ch.upper()}" if ch.isalpha() else _KEYS.get(ch, (ch, 0))[0]
            vk = ord(ch.upper()) if ch.isalnum() else _KEYS.get(ch, (ch, 0))[1]
            base = {"key": ch, "code": code, "windowsVirtualKeyCode": vk}
            await self.t.send("Input.dispatchKeyEvent", {"type": "keyDown", "text": ch, "unmodifiedText": ch, **base})
            await self.t.send("Input.dispatchKeyEvent", {"type": "keyUp", **base})
            await asyncio.sleep(0.05)

    async def select_all_and_delete(self) -> None:
        await self.press("a", "ctrl")
        await self.press("Delete")

    # ------------------------------------------------------------ files / screenshots
    async def set_files(self, sel: str, paths: list[str | Path]) -> None:
        """Attach local files to an <input type=file> (it may be hidden)."""
        await self._helpers()
        r = await self.t.send("Runtime.evaluate", {"expression": _sel(sel)})
        obj = (r.get("result") or {}).get("objectId")
        if not obj:
            raise PageError(f"file input not found: {sel}")
        files = [str(Path(p).resolve()) for p in paths]
        await self.t.send("DOM.setFileInputFiles", {"files": files, "objectId": obj})

    async def screenshot(self, name: str) -> str:
        r = await self.t.send("Page.captureScreenshot", {"format": "png"})
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        path = self.artifacts_dir / f"{name}.png"
        path.write_bytes(base64.b64decode(r["data"]))
        return str(path)

    async def text(self, sel: str = "document.body") -> str:
        return await self.eval(f"(e => e ? e.innerText : '')({_sel(sel)})") or ""

    async def snapshot(self, limit: int = 100) -> dict[str, Any]:
        """Bounded, visible-page snapshot for diagnostics and intelligent button discovery."""
        limit = max(10, min(limit, 300))
        js = r"""(() => {
          const visible = el => !!el && el.isConnected && el.getClientRects().length &&
            getComputedStyle(el).visibility !== 'hidden';
          const norm = s => (s || '').replace(/\u200b|\ufeff/g, '').replace(/\s+/g, ' ').trim();
          const controlSelector = 'button,a,input,select,textarea,[role=button],[role=tab],[role=menuitem]';
          const controls = [...document.querySelectorAll(controlSelector)]
            .filter(visible).slice(0, LIMIT);
          return {
            url: location.href,
            title: document.title,
            readyState: document.readyState,
            body: norm(document.body && document.body.innerText).slice(0, 12000),
            controls: controls.slice(0, LIMIT).map((el, index) => {
              const tag = el.tagName.toLowerCase();
              const disabled = !!el.disabled || el.getAttribute('aria-disabled') === 'true';
              return {
                index,
                tag,
                type: el.getAttribute('type') || '',
                role: el.getAttribute('role') || '',
                text: norm(el.innerText || el.textContent),
                aria: norm(el.getAttribute('aria-label')),
                title: norm(el.getAttribute('title')),
                name: norm(el.name || el.getAttribute('name')),
                placeholder: norm(el.placeholder),
                value: tag === 'input' && el.type !== 'password' ? norm(el.value).slice(0, 300) : '',
                disabled,
              };
            })
          };
        })()""".replace("LIMIT", str(limit))
        data = await self.eval(js)
        return data if isinstance(data, dict) else {"url": "", "title": "", "readyState": "", "body": "", "controls": []}

    async def wait_adaptive(self, expression: str, *, timeout: float = 30, what: str = "") -> Any:
        """Start quickly, back off to a bounded polling interval, and retain the last page errors."""
        deadline = time.monotonic() + timeout
        interval = 0.12
        last_error = ""
        while True:
            try:
                value = await self.eval(expression)
                if value:
                    return value
            except PageError as exc:
                last_error = str(exc)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.sleep(min(interval, remaining))
            interval = min(interval * 1.35, 1.5)
        raise PageError(f"timeout after {timeout:.0f}s waiting for {what or expression}" +
                        (f" ({last_error})" if last_error else ""))

    async def click_best(self, labels: list[str], *, forbidden: list[str] | None = None,
                         timeout: float = 15) -> dict[str, Any] | None:
        """Find and click the highest-ranked visible, enabled control matching human labels."""
        labels = [re.sub(r"\s+", " ", label).strip().casefold() for label in labels if label.strip()]
        forbidden = [re.sub(r"\s+", " ", label).strip().casefold() for label in (forbidden or []) if label.strip()]
        if not labels:
            return None
        js = r"""(async () => {
          const labels = JSON_LABELS;
          const forbidden = JSON_FORBIDDEN;
          const norm = s => (s || '').replace(/\u200b|\ufeff/g, '').replace(/\s+/g, ' ').trim().toLowerCase();
          const visible = el => !!el && el.isConnected && el.getClientRects().length &&
            getComputedStyle(el).visibility !== 'hidden';
          let best = null;
          for (const el of document.querySelectorAll('button,a,[role=button],[role=tab],[role=menuitem]')) {
            if (!visible(el) || el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
            const text = norm(el.innerText || el.textContent);
            const aria = norm(el.getAttribute('aria-label'));
            const haystack = text + ' ' + aria;
            if (forbidden.some(word => haystack.includes(word))) continue;
            let score = -1;
            for (const label of labels) {
              if (!label) continue;
              if (text === label || aria === label) score = Math.max(score, 100);
              else if (text.includes(label) || aria.includes(label)) score = Math.max(score, 75);
              else if (label.includes(text) || label.includes(aria)) score = Math.max(score, 45);
            }
            if (score >= 0 && (!best || score > best.score)) best = {el, score, text, aria};
          }
          if (!best) return null;
          best.el.setAttribute('data-__sp-rank', '1');
          best.el.scrollIntoView({block:'center', inline:'center'});
          await new Promise(resolve => setTimeout(resolve, 120));
          return {score: best.score, text: best.text, aria: best.aria};
        })()""".replace("JSON_LABELS", json.dumps(labels)).replace("JSON_FORBIDDEN", json.dumps(forbidden))
        try:
            result = await self.wait_adaptive(js, timeout=timeout, what="matching enabled button")
        except PageError:
            return None
        if not isinstance(result, dict):
            return None
        await self.click("[data-__sp-rank='1']", wait=2)
        await self.eval("document.querySelectorAll('[data-__sp-rank]').forEach(el => el.removeAttribute('data-__sp-rank'))")
        return result

    # ------------------------------------------------------------
    async def _helpers(self) -> None:
        await self.t.send("Runtime.evaluate", {"expression": HELPERS_JS})
