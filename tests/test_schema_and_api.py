"""Adapter validation (STRUCT-1) and the HTTP API end to end with the offline extractor."""
import copy
import json

import pytest
from fastapi.testclient import TestClient

from backend.schema import AdapterError, ADAPTER_DIR, load_catalog, validate_adapter

CAT = load_catalog()
MOCK = json.loads((ADAPTER_DIR / "mock_portal.json").read_text(encoding="utf-8"))


def test_mock_adapter_is_valid():
    validate_adapter(MOCK, CAT)


def test_adapter_missing_a_field_fails_to_load():
    bad = copy.deepcopy(MOCK)
    del bad["forms"]["caste_certificate"]["fields"]["father_name"]
    with pytest.raises(AdapterError, match="father_name"):
        validate_adapter(bad, CAT)


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.setenv("FORMBOL_EXTRACTOR", "rules")
    import importlib
    import backend.app as appmod
    importlib.reload(appmod)
    return TestClient(appmod.app)


def test_consent_required_then_typed_turns_fill_and_risks_block(client):
    sid = client.post("/session").json()["session_id"]
    assert client.post(f"/session/{sid}/turn", data={"text": "सुनीता"}).status_code == 403
    client.post(f"/session/{sid}/consent")
    st = client.post(f"/session/{sid}/turn", data={"text": "सुनीता"}).json()["state"]
    assert st["fields"]["applicant_name"]["display"] == "सुनीता"
    assert st["question"]["field"] == "father_name"
    assert any(r["id"] == "missing_doc:aadhaar" for r in st["risks"])
    st = client.post(f"/session/{sid}/override", json={"risk": "missing_doc:aadhaar", "reason": "verified_manually"}).json()
    assert not any(r["id"] == "missing_doc:aadhaar" for r in st["risks"])
    assert client.post(f"/session/{sid}/override", json={"risk": "missing_doc:aadhaar", "reason": "because"}).status_code == 400


def test_manual_set_then_slip_hides_ids(client):
    sid = client.post("/session").json()["session_id"]
    client.post(f"/session/{sid}/consent")
    client.post(f"/session/{sid}/manual_set", json={"field": "jan_aadhaar_no", "value": "1234 5678 90"})
    st = client.post(f"/session/{sid}/manual_set", json={"field": "father_name", "value": "रामेश्वर"}).json()
    assert st["fields"]["father_name"]["source"] == "operator"
    slip = client.get(f"/slip/{sid}").text
    assert "रामेश्वर" in slip and "1234567890" not in slip


def test_new_citizen_wipes_session(client):
    sid = client.post("/session").json()["session_id"]
    new = client.post(f"/session/{sid}/new_citizen").json()["session_id"]
    assert new != sid and client.get(f"/session/{sid}/state").status_code == 404


def test_health_and_options(client):
    h = client.get("/health").json()
    assert h["extractor"] == "rules" and h["stt"] == "not_configured" and h["adapters"] == ["mock_portal"]
    assert any(o["value"] == "MEGHWAL" for o in client.get("/options").json()["caste"])


def test_web_demo_serves_without_extension(client):
    home = client.get("/")
    assert home.status_code == 200 and "FormBolBus.portalLoaded" in home.text   # / lands on the web demo
    panel = client.get("/demo/panel").text
    assert '<script src="/web/shim.js"></script><script src="/ext/panel.js"></script>' in panel
    for path in ["/web/bus.js", "/web/shim.js", "/ext/panel.js", "/ext/content.js", "/ext/adapters/mock_portal.json"]:
        assert client.get(path).status_code == 200, path


def test_empty_env_values_count_as_unset(monkeypatch):
    # docker-compose passes KEY= for keys left blank; that must not pick an empty model or extractor
    for k in ["SARVAM_API_KEY", "ANTHROPIC_API_KEY", "FORMBOL_EXTRACTOR", "FORMBOL_STT_MODEL", "REPLAY"]:
        monkeypatch.setenv(k, "")
    import importlib
    import backend.app as appmod
    importlib.reload(appmod)
    h = TestClient(appmod.app).get("/health").json()
    assert h["stt"] == "not_configured" and h["extractor"] == "rules" and h["replay"] == "off"
