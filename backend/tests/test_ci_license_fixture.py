"""The CI-only license fixture must round-trip through the shipping PM2 verifier."""
import importlib.util
from pathlib import Path

import pytest

import license as shipping_license


def test_ci_license_fixture_roundtrip(monkeypatch, tmp_path):
    path = Path(__file__).resolve().parents[2] / "scripts" / "prepare_ci_e2e.py"
    spec = importlib.util.spec_from_file_location("prepare_ci_e2e", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    settings, key = module.generate()
    assert key.startswith("PM2-")
    assert "LICENSE_SIGN_PRIVATE_KEY" not in settings
    # Avoid reading any host-local license configuration; use only the
    # disposable authority generated for this test, without bypassing crypto.
    monkeypatch.setattr(shipping_license, "_load_setting", lambda name: settings.get(name, ""))
    path = tmp_path / "license.key"
    path.write_text(key, encoding="utf-8")
    monkeypatch.setattr(shipping_license, "LICENSE_FILE", str(path))
    monkeypatch.setattr(shipping_license, "_cached_license", None)
    monkeypatch.setattr(shipping_license, "_cache_time", None)
    info = shipping_license.get_license_info(force_refresh=True)
    assert info["valid"] and info["activated"] and not info["expired"]
    assert info["customer"] == "CI acceptance only"
    assert "hosts" in info["features"]
    body, sig = key.rsplit(".", 1)
    invalid = body + "." + ("0" if sig[0] != "0" else "1") + sig[1:]
    with pytest.raises(shipping_license.LicenseError):
        shipping_license.decode_license(invalid)
    with pytest.raises(shipping_license.LicenseError):
        shipping_license.decode_license("PM1-invalid")
