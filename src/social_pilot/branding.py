"""Channel branding assets: logo and banner generated from the brand kit.

Two sources, selected by SOCIAL_PILOT_IMAGE_PROVIDER:

- "openai-compatible": one POST to {base}/images/generations per asset, reusing the
  configured LLM endpoint, key and timeout. A provider failure raises BrandingError
  and writes nothing, so an operator never mistakes a placeholder for generated art.
- "none" (default): deterministic local placeholders rendered with the standard
  library only (PNG via zlib; an editable SVG source is saved alongside). They are
  clean and correctly sized, but deliberately plain; configure a provider or replace
  the files with real art before publishing the channel.

The banner PNG is what `youtube-setup --apply` uploads. YouTube accepts PNG/JPEG/GIF/BMP
for banners; the SVGs are for local editing only.
"""
from __future__ import annotations

import base64
import hashlib
import json
import struct
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from xml.sax.saxutils import escape

from .config import Settings

PNG_SIG = b"\x89PNG\r\n\x1a\n"
MAX_BANNER_BYTES = 6 * 1024 * 1024  # YouTube's documented banner upload limit
SIZES = {"logo": (800, 800), "banner": (2560, 1440)}  # YouTube's documented artwork sizes
_API_SIZES = {"logo": "1024x1024", "banner": "1792x1024"}


class BrandingError(RuntimeError):
    """Asset generation failed; nothing was written."""


# 5x7 bitmap font for the deterministic placeholder monogram (ASCII only).
_FONT = {
    " ": ["00000"] * 7,
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01110", "10001", "10000", "10000", "10000", "10001", "01110"],
    "D": ["11100", "10010", "10001", "10001", "10001", "10010", "11100"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01110", "10001", "10000", "10111", "10001", "10001", "01111"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["01110", "00100", "00100", "00100", "00100", "00100", "01110"],
    "J": ["00111", "00010", "00010", "00010", "00010", "10010", "01100"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "Q": ["01110", "10001", "10001", "10001", "10101", "10010", "01101"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "V": ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10101", "10101", "11011", "10001"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "01010", "00100", "00100", "00100", "00100"],
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00110", "01000", "10000", "11111"],
    "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["01110", "10000", "10000", "11110", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00001", "01110"],
    "-": ["00000", "00000", "00000", "01110", "00000", "00000", "00000"],
    ".": ["00000", "00000", "00000", "00000", "00000", "01100", "01100"],
    "&": ["01100", "10010", "10100", "01000", "10101", "10010", "01101"],
    "?": ["01110", "10001", "00001", "00110", "00100", "00000", "00100"],
}


def _hsv_rgb(h: float, s: float, v: float) -> tuple[int, int, int]:
    i = int(h * 6) % 6
    f = h * 6 - int(h * 6)
    p, q, t = v * (1 - s), v * (1 - f * s), v * (1 - (1 - f) * s)
    r, g, b = ((v, t, p), (q, v, p), (p, v, t), (p, q, v), (t, p, v), (v, p, q))[i]
    return round(r * 255), round(g * 255), round(b * 255)


def palette(name: str) -> dict:
    """Deterministic two-color gradient plus a readable foreground, from the brand name."""
    digest = hashlib.sha256(name.encode("utf-8")).digest()
    h = digest[0] / 255
    top = _hsv_rgb(h, 0.55, 0.92)
    bottom = _hsv_rgb((h + 0.08 + digest[1] / 2550) % 1.0, 0.65, 0.55)
    luminance = (top[0] + bottom[0]) * 0.3 + (top[1] + bottom[1]) * 0.55 + (top[2] + bottom[2]) * 0.15
    ink = (24, 28, 36) if luminance > 300 else (245, 246, 250)
    return {"top": top, "bottom": bottom, "ink": ink}


def monogram(name: str) -> str:
    """One or two ASCII initials for the placeholder art."""
    slug = "".join(ch if ch.isascii() and ch.isalnum() else " " for ch in name).split()
    letters = "".join(word[0] for word in slug[:2]).upper()
    return letters or "SP"


def _text_mask(text: str, scale: int) -> tuple[int, int, list[bytes]]:
    glyphs = [_FONT.get(ch, _FONT["?"]) for ch in text]
    width = (6 * len(glyphs) - 1) * scale
    rows: list[bytes] = []
    for gy in range(7):
        line = bytearray(width)
        for gi, glyph in enumerate(glyphs):
            for gx in range(5):
                if glyph[gy][gx] == "1":
                    start = (gi * 6 + gx) * scale
                    line[start:start + scale] = b"\x01" * scale
        for _ in range(scale):
            rows.append(bytes(line))
    return width, 7 * scale, rows


def render_placeholder_png(name: str, width: int, height: int) -> bytes:
    """Deterministic gradient PNG with the brand monogram. Standard library only."""
    colors = palette(name)
    top, bottom, ink = colors["top"], colors["bottom"], colors["ink"]
    text = monogram(name)
    scale = max(4, min(int(height * 0.42 / 7), int(width * 0.6 / max(1, 6 * len(text) - 1))))
    mask_w, mask_h, mask_rows = _text_mask(text, scale)
    x0, y0 = (width - mask_w) // 2, (height - mask_h) // 2

    def rows():
        for y in range(height):
            ratio = y / max(1, height - 1)
            color = bytes(round(top[c] + (bottom[c] - top[c]) * ratio) for c in range(3))
            row = bytearray(color * width)
            if y0 <= y < y0 + mask_h:
                mask = mask_rows[y - y0]
                for x in range(mask_w):
                    if mask[x]:
                        row[(x0 + x) * 3:(x0 + x) * 3 + 3] = bytes(ink)
            yield bytes(row)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    raw = b"".join(b"\x00" + row for row in rows())
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return PNG_SIG + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def render_placeholder_svg(name: str, subtitle: str, width: int, height: int) -> str:
    """Editable source for the placeholder, with the full brand name as real text."""
    colors = palette(name)
    rgb = lambda c: f"rgb{c}"  # noqa: E731
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">\n'
        f'  <defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1">\n'
        f'    <stop offset="0" stop-color="{rgb(colors["top"])}"/>'
        f'<stop offset="1" stop-color="{rgb(colors["bottom"])}"/>\n'
        f'  </linearGradient></defs>\n'
        f'  <rect width="{width}" height="{height}" fill="url(#g)"/>\n'
        f'  <text x="{width // 2}" y="{height // 2}" fill="{rgb(colors["ink"])}" text-anchor="middle" '
        f'font-family="sans-serif" font-weight="bold" font-size="{height // 8}">{escape(name)}</text>\n'
        f'  <text x="{width // 2}" y="{height // 2 + height // 8}" fill="{rgb(colors["ink"])}" '
        f'text-anchor="middle" font-family="sans-serif" font-size="{height // 16}">'
        f'{escape(subtitle)}</text>\n</svg>\n'
    )


def _prompt(kind: str, name: str, niche: str, description: str) -> str:
    if kind == "logo":
        return (f"Minimal flat vector logo for a YouTube channel named '{name}' about {niche}. "
                "One clean geometric mark centered on a solid background, high contrast, no text, no letters.")
    return (f"YouTube channel banner for '{name}', a channel about {niche}. {description[:200]} "
            "Flat modern illustration, wide composition, safe empty center for overlays, no text, no watermark.")


def _api_image(cfg: Settings, prompt: str, size: str) -> bytes:
    request = urllib.request.Request(
        cfg.llm_base_url.rstrip("/") + "/images/generations",
        data=json.dumps({"model": cfg.image_model, "prompt": prompt, "n": 1,
                         "size": size, "response_format": "b64_json"}).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {cfg.llm_api_key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=max(cfg.llm_timeout, 120)) as response:
            if response.status != 200:
                raise BrandingError(f"Image provider returned HTTP {response.status}")
            body = json.loads(response.read(16 * 1024 * 1024))
        data = base64.b64decode(body["data"][0]["b64_json"], validate=True)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise BrandingError(f"Image provider unreachable ({type(exc).__name__})") from exc
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise BrandingError("Image provider returned an unusable answer") from exc
    if not data.startswith(PNG_SIG) or len(data) > 16 * 1024 * 1024:
        raise BrandingError("Image provider did not return a PNG image")
    return data


def _kit_brand(cfg: Settings) -> tuple[str, str, str]:
    try:
        raw = json.loads((cfg.home / "brand" / "brand-kit.json").read_text(encoding="utf-8"))
        name = raw["platforms"]["youtube"]["display_name"].strip()
        description = raw["platforms"]["youtube"]["description"].strip()
        niche = str(raw.get("niche_key", "")).strip()
        if not name:
            raise ValueError
        return name, niche, description
    except (KeyError, ValueError, TypeError, FileNotFoundError) as exc:
        raise BrandingError("Missing or invalid brand kit. Run social-pilot onboard or brandkit first.") from exc


def generate_assets(cfg: Settings) -> dict:
    """Write logo/banner assets under brand/assets/. Returns a manifest dict."""
    name, niche, description = _kit_brand(cfg)
    folder = cfg.home / "brand" / "assets"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    provider = cfg.image_provider
    manifest: dict = {"provider": provider, "name": name, "assets": {}}
    for kind, (width, height) in SIZES.items():
        if provider == "openai-compatible":
            prompt = _prompt(kind, name, niche, description)
            png = _api_image(cfg, prompt, _API_SIZES[kind])
            note = {"prompt": prompt, "model": cfg.image_model}
        else:
            png = render_placeholder_png(name, width, height)
            svg = render_placeholder_svg(name, niche, width, height)
            (folder / f"{kind}.svg").write_text(svg, encoding="utf-8")
            note = {"fallback": "local placeholder; configure SOCIAL_PILOT_IMAGE_PROVIDER for generated art"}
        path = folder / f"{kind}.png"
        path.write_bytes(png)
        manifest["assets"][kind] = {"file": str(path), "width": width, "height": height,
                                    "bytes": len(png), "sha256": hashlib.sha256(png).hexdigest(), **note}
    (folder / "assets.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def banner_asset(cfg: Settings) -> dict | None:
    """The uploadable banner file, or None when it has not been generated yet."""
    path = Path(cfg.home / "brand" / "assets" / "banner.png")
    if not path.is_file():
        return None
    data = path.read_bytes()
    if not data.startswith(PNG_SIG) or len(data) > MAX_BANNER_BYTES:
        raise BrandingError("brand/assets/banner.png is not a valid PNG within YouTube's 6 MiB banner limit. "
                            "Regenerate it with social-pilot brandassets.")
    return {"path": str(path), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
