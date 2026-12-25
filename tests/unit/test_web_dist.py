from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from omni_bi.api import app as app_module
from omni_bi.config import Settings


def _make_dist(root: Path) -> Path:
    dist = root / "web" / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text("<html><body>vernier</body></html>")
    (assets / "index.js").write_text("console.log('ok');")
    return dist


def test_find_web_dist_falls_back_to_venv_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_app = (
        tmp_path / "venv" / "lib" / "python3.12" / "site-packages" / "omni_bi" / "api" / "app.py"
    )
    dist = _make_dist(tmp_path)
    venv = tmp_path / "venv"
    venv.mkdir()
    monkeypatch.setattr(app_module, "__file__", str(fake_app))
    monkeypatch.setattr(app_module.sys, "prefix", str(venv))
    monkeypatch.chdir(venv)

    assert app_module._find_web_dist() == dist.resolve()


def test_find_web_dist_falls_back_to_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_app = tmp_path / "site-packages" / "omni_bi" / "api" / "app.py"
    dist = _make_dist(tmp_path / "workdir")
    monkeypatch.setattr(app_module, "__file__", str(fake_app))
    monkeypatch.setattr(app_module.sys, "prefix", str(tmp_path / "other" / "venv"))
    monkeypatch.chdir(tmp_path / "workdir")

    assert app_module._find_web_dist() == dist.resolve()


async def test_create_app_serves_root_and_assets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    dist = _make_dist(tmp_path)
    monkeypatch.setattr(app_module, "WEB_DIST", dist.resolve())
    app = app_module.create_app(settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        root = await client.get("/")
        asset = await client.get("/assets/index.js")

    assert root.status_code == 200
    assert "vernier" in root.text
    assert asset.status_code == 200
    assert "console.log('ok')" in asset.text
