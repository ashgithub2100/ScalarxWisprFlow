"""Citizen mode: a spoken need -> service, counter steps and documents, or a hand-off to a person."""
import pytest
from fastapi.testclient import TestClient

from backend import citizen
from backend.schema import load_catalog

CAT = load_catalog()
G = citizen.load_guidance()


def test_every_guidance_entry_is_a_known_service():
    assert set(G["services"]) <= set(CAT.services)


@pytest.mark.parametrize("said,service", [
    ("मुझे बुढ़ापे की पेंशन चाहिए", "old_age_pension"),
    ("बेटी के लिए वजीफा", "scholarship"),
    ("जाति का सर्टिफिकेट बनवाना है", "caste_certificate"),
    ("आय प्रमाण पत्र चाहिए पेंशन के लिए", "income_certificate"),   # longer phrase wins
    ("मूल निवास बनवाना है", "domicile_certificate"),
])
def test_need_matches_service(said, service):
    assert citizen.match_need(CAT, G, said) == service


def test_answer_only_says_what_the_files_hold():
    out = citizen.answer(CAT, G, "पेंशन चाहिए", "old_age_pension")
    assert out["documents"] == [d["label"] for d in CAT.services["old_age_pension"]["documents"]]
    assert all(d in out["say"] for d in out["documents"])
    assert not out["escalate"]


def test_unknown_need_and_unsure_questions_go_to_a_person():
    out = citizen.answer(CAT, G, "मेरा खेत का झगड़ा है", citizen.match_need(CAT, G, "मेरा खेत का झगड़ा है"))
    assert out["service"] is None and out["escalate"]
    out = citizen.answer(CAT, G, "पेंशन कितनी मिलेगी", "old_age_pension")
    assert out["escalate"] and out["say"].startswith(G["always"]["unsure"])


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.setenv("FORMBOL_EXTRACTOR", "rules")
    import importlib
    import backend.app as appmod
    importlib.reload(appmod)
    return TestClient(appmod.app)


def test_citizen_api(client):
    r = client.post("/citizen/ask", data={"text": "बुजुर्ग पेंशन का फॉर्म"}).json()
    assert r["service"] == "old_age_pension" and r["heard"] == "बुजुर्ग पेंशन का फॉर्म" and r["audio"] is None
    assert client.post("/citizen/ask", data={"text": " "}).status_code == 400
    assert client.post("/citizen/ask", files={"audio": ("a.webm", b"x" * 3000, "audio/webm")}).status_code == 400
    assert client.get("/web/citizen.html").status_code == 200


def test_llm_need_picks_only_a_listed_service():
    import asyncio
    from types import SimpleNamespace
    from backend.pipeline import ClaudeExtractor

    class FakeMessages:
        def __init__(self, reply): self.reply = reply
        async def create(self, **kw):
            return SimpleNamespace(content=[SimpleNamespace(type="text", text=self.reply)])

    def ext(reply):
        client = SimpleNamespace(with_options=lambda **kw: SimpleNamespace(messages=FakeMessages(reply)))
        return ClaudeExtractor(client=client)

    services = {"old_age_pension": "वृद्धावस्था पेंशन"}
    assert asyncio.run(ext('{"service": "old_age_pension"}').need("बाबा की पेंशन", services)) == "old_age_pension"
    assert asyncio.run(ext('{"service": "none"}').need("खेत का झगड़ा", services)) is None
    assert asyncio.run(ext('{"service": "hack"}').need("x", services)) is None
    assert asyncio.run(ext('not json').need("x", services)) is None


def test_checklist_names_what_is_missing():
    have = ["aadhaar", "jan_aadhaar", "bank_passbook", "photo"]
    out = citizen.checklist(CAT, "old_age_pension", have)
    assert out["missing"] == ["आय प्रमाण पत्र", "विकलांगता प्रमाण पत्र (अगर विकलांगता है)"]
    assert "आय प्रमाण पत्र" in out["say"]
    assert citizen.checklist(CAT, "old_age_pension", [d["id"] for d in CAT.services["old_age_pension"]["documents"]])["missing"] == []


def test_long_numbers_never_pass_through():
    assert citizen.mask_numbers("मेरा आधार 1234 5678 9012 है") == "मेरा आधार ••••है"
    assert citizen.mask_numbers("उम्र 66 साल") == "उम्र 66 साल"


def test_checklist_and_slip_api(client):
    r = client.post("/citizen/checklist", json={"service": "scholarship", "have": ["aadhaar"]}).json()
    assert "राजस्थान का मूल निवास प्रमाण पत्र" in r["missing"]
    assert client.post("/citizen/checklist", json={"service": "nope"}).status_code == 400
    slip = client.get("/citizen/slip", params={"service": "scholarship", "have": "aadhaar"}).text
    assert "☑ आधार" in slip and "अभी नहीं है" in slip and "myscheme.gov.in" in slip
    heard = client.post("/citizen/ask", data={"text": "पेंशन चाहिए आधार 123456789012"}).json()["heard"]
    assert "123456789012" not in heard


def test_bench_never_picks_the_wrong_service():
    import asyncio
    from backend import bench
    r = asyncio.run(bench.run())
    assert r["wrong_service"] == 0              # a miss goes to a person; a wrong guess misleads
    assert r["handed_off_correctly"] == r["should_hand_off"]
    assert r["accuracy"] >= 0.8


def test_sourced_services_name_their_source():
    out = citizen.answer(CAT, G, "पेंशन चाहिए", "old_age_pension")
    assert out["source"]["url"].startswith("https://www.myscheme.gov.in/")
    assert "माई स्कीम" in out["say"] and G["always"]["no_source"] not in out["say"]
    caste = citizen.answer(CAT, G, "जाति प्रमाण पत्र", "caste_certificate")
    assert caste["source"]["url"].startswith("https://emitra.rajasthan.gov.in/") and "शपथ पत्र" in caste["say"]
    # services still without an official page say so out loud
    assert G["always"]["no_source"] in citizen.answer(CAT, G, "आय प्रमाण पत्र", "income_certificate")["say"]
