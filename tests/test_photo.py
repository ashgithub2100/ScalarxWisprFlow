"""Fill from a document photo: from this computer, or from a phone through a short-lived QR link."""
import asyncio
import base64
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.pipeline import ClaudeExtractor
from backend.schema import load_catalog

JPEG = b"\xff\xd8\xff" + b"x" * 100


class FakeReader:
    """Stands in for Claude reading a document: a name, and an ID number that must be refused."""
    name = "fake"

    def __init__(self):
        self.calls = []

    async def read_document(self, catalog, form_id, data, mime):
        self.calls.append((form_id, len(data), mime))
        return [{"op": "set", "field": "applicant_name", "value": "सुनीता देवी"},
                {"op": "set", "field": "jan_aadhaar_no", "value": "1234567890"}]


@pytest.fixture()
def appmod(monkeypatch):
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.delenv("FORMBOL_PUBLIC_URL", raising=False)
    monkeypatch.setenv("FORMBOL_EXTRACTOR", "rules")
    import importlib
    import backend.app as mod
    importlib.reload(mod)
    return mod


def _session(client):
    sid = client.post("/session").json()["session_id"]
    client.post(f"/session/{sid}/consent")
    return sid


def test_photo_fills_spoken_fields_only(appmod):
    client = TestClient(appmod.app)
    sid = client.post("/session").json()["session_id"]
    photo = {"file": ("doc.jpg", JPEG, "image/jpeg")}
    assert client.post(f"/session/{sid}/photo", files=photo).status_code == 403    # consent first
    client.post(f"/session/{sid}/consent")
    r = client.post(f"/session/{sid}/photo", files=photo)
    assert r.status_code == 503 and "ANTHROPIC_API_KEY" in r.json()["detail"]     # rules extractor cannot read photos

    appmod.pipeline.extractor = reader = FakeReader()
    assert client.post(f"/session/{sid}/photo", files={"file": ("a.gif", b"GIF8", "image/gif")}).status_code == 415
    res = client.post(f"/session/{sid}/photo", files=photo).json()
    assert [a["field"] for a in res["applied"]] == ["applicant_name"]              # never the ID number
    st = res["state"]
    assert st["fields"]["applicant_name"]["display"] == "सुनीता देवी"
    assert "jan_aadhaar_no" not in st["fields"]
    assert st["photos"] == 1 and st["turns"][-1]["heard"] == "📷 दस्तावेज़ की फ़ोटो"
    assert reader.calls == [("caste_certificate", len(JPEG), "image/jpeg")]


def test_photo_keeps_what_the_operator_typed(appmod):
    client = TestClient(appmod.app)
    sid = _session(client)
    client.post(f"/session/{sid}/manual_set", json={"field": "applicant_name", "value": "सुनीता"})
    appmod.pipeline.extractor = FakeReader()
    st = client.post(f"/session/{sid}/photo", files={"file": ("d.jpg", JPEG, "image/jpeg")}).json()["state"]
    assert st["fields"]["applicant_name"]["display"] == "सुनीता"


def test_phone_link_sends_photos_into_the_session(appmod):
    client = TestClient(appmod.app)
    sid = _session(client)
    appmod.pipeline.extractor = FakeReader()
    link = client.post(f"/session/{sid}/phone_link").json()
    assert link["url"].startswith("http://testserver/p/") and link["expires_s"] == 600
    assert base64.b64decode(link["qr_svg_b64"]).startswith(b"<svg")
    path = link["url"].removeprefix("http://testserver")
    assert client.get(path).status_code == 200
    out = client.post(path + "/photo", files={"file": ("d.jpg", JPEG, "image/jpeg")}).json()
    assert out == {"filled": ["आवेदक का नाम"], "check": []}                       # names of fields, no values
    assert client.get(f"/session/{sid}/state").json()["photos"] == 1

    assert client.get("/p/not-a-token").status_code == 410
    client.post(f"/session/{sid}/new_citizen")                                    # the old citizen's link stops
    assert client.post(path + "/photo", files={"file": ("d.jpg", JPEG, "image/jpeg")}).status_code == 410


def test_phone_link_needs_a_reachable_server(appmod, monkeypatch):
    local = TestClient(appmod.app, base_url="http://127.0.0.1:8000")
    sid = _session(local)
    assert local.post(f"/session/{sid}/phone_link").json()["url"] is None
    monkeypatch.setenv("FORMBOL_PUBLIC_URL", "https://formbol.example.in/")
    assert local.post(f"/session/{sid}/phone_link").json()["url"].startswith("https://formbol.example.in/p/")


def test_claude_reads_the_document_as_an_image():
    sent = {}

    class FakeMessages:
        async def create(self, **kw):
            sent.update(kw)
            ops = ('{"ops": [{"op": "set", "field": "applicant_name", "value": "सुनीता"},'
                   ' {"op": "correct", "field": "father_name", "value": "x"}]}')
            return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=ops)])

    client = SimpleNamespace(with_options=lambda **kw: SimpleNamespace(messages=FakeMessages()))
    ops = asyncio.run(ClaudeExtractor(client=client).read_document(load_catalog(), "caste_certificate", JPEG, "image/jpeg"))
    assert ops == [{"op": "set", "field": "applicant_name", "value": "सुनीता"}]   # a photo only sets
    block = sent["messages"][0]["content"][0]
    assert block["type"] == "image" and block["source"]["media_type"] == "image/jpeg"
    assert base64.b64decode(block["source"]["data"]) == JPEG
    assert sent["model"] == "claude-opus-5-5" and "jan_aadhaar_no" not in sent["system"]
