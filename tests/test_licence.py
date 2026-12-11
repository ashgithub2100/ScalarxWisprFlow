import datetime as dt
import importlib
import json

from fastapi.testclient import TestClient

from backend import licence


def _store(tmp_path, until="2027-01-31", devices=1):
    p = tmp_path / "licences.json"
    p.write_text(json.dumps({"keys": {licence._hash("fb-good"): {"shop": "Ram e-Mitra", "until": until, "devices": devices}}}))
    return p


def test_check_key_expiry_and_device_limit(tmp_path):
    lic = licence.Licences(_store(tmp_path))
    day = dt.date(2027, 1, 15)
    assert lic.check(None, "pc1", day) == licence.INVALID
    assert lic.check("fb-wrong", "pc1", day) == licence.INVALID
    assert lic.check("fb-good", "pc1", day) is None
    assert lic.check("fb-good", "pc1", day) is None            # same computer again
    assert lic.check("fb-good", "pc2", day) == licence.TOO_MANY
    assert lic.check("fb-good", "pc1", dt.date(2027, 2, 1)) == licence.EXPIRED


def test_renewal_works_without_restart(tmp_path):
    p = _store(tmp_path, until="2026-01-01")
    lic = licence.Licences(p)
    assert lic.check("fb-good", "pc1") == licence.EXPIRED
    _store(tmp_path, until="2999-01-01")
    assert lic.check("fb-good", "pc1") is None


def _client(monkeypatch, path=None):
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.setenv("FORMBOL_EXTRACTOR", "rules")
    if path:
        monkeypatch.setenv("FORMBOL_LICENCES", str(path))
    else:
        monkeypatch.delenv("FORMBOL_LICENCES", raising=False)
    import backend.app as appmod
    importlib.reload(appmod)
    return TestClient(appmod.app)


def test_server_asks_for_a_key_only_when_licences_are_on(tmp_path, monkeypatch):
    open_c = _client(monkeypatch)
    assert open_c.post("/session").status_code == 200 and open_c.get("/health").json()["licence"] is False

    c = _client(monkeypatch, _store(tmp_path, until="2999-01-01", devices=2))
    r = c.post("/session")
    assert r.status_code == 402 and r.json()["detail"] == licence.INVALID
    assert c.post("/citizen/ask", data={"text": "पेंशन"}).status_code == 402
    ok = {"X-FormBol-Key": "fb-good", "X-FormBol-Device": "pc1"}
    assert c.post("/session", headers=ok).status_code == 200
    assert c.post("/citizen/ask", data={"text": "पेंशन"}, headers=ok).status_code == 200
    # free pages stay open: health, the demo, the slip
    assert c.get("/health").status_code == 200 and c.get("/health").json()["licence"] is True
    assert c.get("/citizen/slip", params={"service": "scholarship"}).status_code == 200
