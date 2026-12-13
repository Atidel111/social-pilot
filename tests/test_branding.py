import base64
import json
import struct
import urllib.error
import urllib.request
import zlib

import pytest

from social_pilot.branding import (
    BrandingError,
    banner_asset,
    generate_assets,
    monogram,
    render_placeholder_png,
)
from social_pilot.config import Settings

KIT = {
    "niche_key": "tech-ar",
    "created": "2026-12-13T00:00:00+00:00",
    "platforms": {"youtube": {"display_name": "تقنية بالعربية", "handle": "techar",
                              "description": "شرح تقني مبسط", "keywords": ["tech"]}},
}


def write_kit(home):
    folder = home / "brand"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "brand-kit.json").write_text(json.dumps(KIT, ensure_ascii=False), encoding="utf-8")


def png_size(data: bytes) -> tuple[int, int]:
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    assert data[12:16] == b"IHDR"
    return struct.unpack(">II", data[16:24])


def test_placeholder_png_valid_deterministic_and_distinct():
    first = render_placeholder_png("Arabic Tech", 120, 90)
    assert png_size(first) == (120, 90)
    assert render_placeholder_png("Arabic Tech", 120, 90) == first
    assert render_placeholder_png("Arabic Tech", 120, 90) != render_placeholder_png("Gaming Daily", 120, 90)
    # The IDAT payload must be real zlib data over raw scanlines.
    start = data_start = first.index(b"IDAT") + 4
    end = data_start + struct.unpack(">I", first[start - 8:start - 4])[0]
    raw = zlib.decompress(first[start:end])
    assert len(raw) == 90 * (1 + 120 * 3)


def test_monogram_ascii_initials_with_fallback():
    assert monogram("Tech Daily") == "TD"
    assert monogram("تقنية بالعربية") == "SP"
    assert monogram("1up gaming") == "1G"


def test_generate_assets_offline_placeholders(tmp_path):
    cfg = Settings(tmp_path)
    write_kit(tmp_path)
    manifest = generate_assets(cfg)
    assert manifest["provider"] == "none"
    for kind, size in (("logo", (800, 800)), ("banner", (2560, 1440))):
        asset = manifest["assets"][kind]
        data = (tmp_path / "brand" / "assets" / f"{kind}.png").read_bytes()
        assert png_size(data) == size and len(data) == asset["bytes"]
        svg = (tmp_path / "brand" / "assets" / f"{kind}.svg").read_text(encoding="utf-8")
        assert "تقنية بالعربية" in svg
        assert "fallback" in asset
    stored = json.loads((tmp_path / "brand" / "assets" / "assets.json").read_text(encoding="utf-8"))
    assert stored == manifest


def test_generate_assets_requires_brand_kit(tmp_path):
    with pytest.raises(BrandingError, match="brand kit"):
        generate_assets(Settings(tmp_path))


def api_cfg(tmp_path):
    return Settings(tmp_path, image_provider="openai-compatible", llm_api_key="key",
                    llm_base_url="https://provider.example.test/v1", image_model="img-1")


def fake_response(payload: bytes):
    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit=-1):
            return payload

    return Response()


def test_generate_assets_from_provider(tmp_path, monkeypatch):
    cfg = api_cfg(tmp_path)
    write_kit(tmp_path)
    logo_png = render_placeholder_png("L", 8, 8)
    banner_png = render_placeholder_png("B", 8, 8)
    calls = []

    def fake_urlopen(request, timeout=0):
        body = json.loads(request.data)
        calls.append((request.full_url, body, request.headers["Authorization"], timeout))
        png = logo_png if len(calls) == 1 else banner_png
        return fake_response(json.dumps({"data": [{"b64_json": base64.b64encode(png).decode()}]}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    manifest = generate_assets(cfg)
    assert manifest["provider"] == "openai-compatible"
    assert (tmp_path / "brand" / "assets" / "logo.png").read_bytes() == logo_png
    assert (tmp_path / "brand" / "assets" / "banner.png").read_bytes() == banner_png
    assert [call[1]["size"] for call in calls] == ["1024x1024", "1792x1024"]
    assert all(call[0] == "https://provider.example.test/v1/images/generations" for call in calls)
    assert all(call[1]["model"] == "img-1" for call in calls)
    assert all("تقنية بالعربية" in call[1]["prompt"] for call in calls)
    assert not (tmp_path / "brand" / "assets" / "logo.svg").exists()


def test_provider_failure_writes_nothing(tmp_path, monkeypatch):
    cfg = api_cfg(tmp_path)
    write_kit(tmp_path)

    def down(request, timeout=0):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(urllib.request, "urlopen", down)
    with pytest.raises(BrandingError, match="unreachable"):
        generate_assets(cfg)
    assert not (tmp_path / "brand" / "assets" / "logo.png").exists()


def test_provider_must_return_png(tmp_path, monkeypatch):
    cfg = api_cfg(tmp_path)
    write_kit(tmp_path)
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda request, timeout=0: fake_response(json.dumps({"data": [{"b64_json": "aGVsbG8="}]}).encode()))
    with pytest.raises(BrandingError, match="PNG"):
        generate_assets(cfg)


def test_banner_asset_validation(tmp_path):
    cfg = Settings(tmp_path)
    assert banner_asset(cfg) is None
    folder = tmp_path / "brand" / "assets"
    folder.mkdir(parents=True)
    (folder / "banner.png").write_bytes(b"not a png")
    with pytest.raises(BrandingError, match="banner"):
        banner_asset(cfg)
    (folder / "banner.png").write_bytes(render_placeholder_png("X", 16, 16))
    assert banner_asset(cfg)["bytes"] > 0


def test_image_provider_config_validation(monkeypatch, tmp_path):
    monkeypatch.setenv("SOCIAL_PILOT_HOME", str(tmp_path))
    monkeypatch.setenv("SOCIAL_PILOT_IMAGE_PROVIDER", "bogus")
    with pytest.raises(ValueError, match="IMAGE_PROVIDER"):
        Settings.from_env()
    monkeypatch.setenv("SOCIAL_PILOT_IMAGE_PROVIDER", "openai-compatible")
    with pytest.raises(ValueError, match="API_KEY"):
        Settings.from_env()
    monkeypatch.setenv("SOCIAL_PILOT_LLM_API_KEY", "key")
    monkeypatch.setenv("SOCIAL_PILOT_LLM_BASE_URL", "http://provider.example.test")
    with pytest.raises(ValueError, match="HTTPS"):
        Settings.from_env()
    monkeypatch.setenv("SOCIAL_PILOT_LLM_BASE_URL", "https://provider.example.test/v1")
    cfg = Settings.from_env()
    assert cfg.image_provider == "openai-compatible" and cfg.image_model == "gpt-image-1"
    monkeypatch.delenv("SOCIAL_PILOT_IMAGE_PROVIDER")
    assert Settings.from_env().image_provider == "none"
