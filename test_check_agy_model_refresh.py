import importlib.machinery
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _load_plugin():
    path = Path(__file__).resolve().parent / "check_agy_model_refresh"
    loader = importlib.machinery.SourceFileLoader("check_agy_model_refresh", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_ok_fresh_status(tmp_path):
    plugin = _load_plugin()
    now = datetime(2026, 12, 28, 14, 0, tzinfo=timezone.utc)
    p = tmp_path / "refresh-status.json"
    p.write_text(
        json.dumps({"ok": True, "timestamp": (now - timedelta(hours=2)).isoformat(), "model": "gemini-helium-low"}),
        encoding="utf-8",
    )
    code, msg = plugin.evaluate(p, now=now)
    assert code == plugin.OK
    assert "model=gemini-helium-low" in msg


def test_critical_on_failure(tmp_path):
    plugin = _load_plugin()
    now = datetime(2026, 12, 28, 14, 0, tzinfo=timezone.utc)
    p = tmp_path / "refresh-status.json"
    p.write_text(
        json.dumps({"ok": False, "timestamp": now.isoformat(), "error": "agy models failed (exit 1): Please sign in"}),
        encoding="utf-8",
    )
    code, msg = plugin.evaluate(p, now=now)
    assert code == plugin.CRITICAL
    assert "Please sign in" in msg


def test_warning_on_stale_status(tmp_path):
    plugin = _load_plugin()
    now = datetime(2026, 12, 28, 14, 0, tzinfo=timezone.utc)
    p = tmp_path / "refresh-status.json"
    p.write_text(
        json.dumps({"ok": True, "timestamp": (now - timedelta(days=12)).isoformat(), "model": "gemini-helium-low"}),
        encoding="utf-8",
    )
    code, msg = plugin.evaluate(p, now=now)
    assert code == plugin.WARNING
    assert "stale" in msg


def test_warning_when_missing(tmp_path):
    plugin = _load_plugin()
    code, msg = plugin.evaluate(tmp_path / "missing.json")
    assert code == plugin.WARNING
    assert "missing" in msg
