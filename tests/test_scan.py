"""Page mode: reading an application form FormBol has no map for (backend/scan.py and its API)."""
import pytest
from fastapi.testclient import TestClient

from backend import rules, scan
from backend.schema import load_catalog

CAT = load_catalog()

# What the extension's scanPage() sends for the old-style table page (portal/domicile.html).
DOMICILE = {"title": "मूल निवास प्रमाण पत्र — मॉक पोर्टल", "heading": "मूल निवास प्रमाण पत्र हेतु आवेदन",
            "url": "http://x/portal/domicile.html", "fields": [
    {"selector": "#n", "label": "आवेदक का नाम / Applicant Name *", "type": "text", "required": True},
    {"selector": "#f", "label": "पिता/पति का नाम / Father's/Husband's Name *", "type": "text", "required": True},
    {"selector": "[name=g]", "label": "लिंग / Gender *", "type": "radio",
     "options": [{"value": "1", "label": "पुरुष"}, {"value": "2", "label": "महिला"}, {"value": "3", "label": "अन्य"}]},
    {"selector": "#d", "label": "जन्म तिथि / Date of Birth *", "type": "date"},
    {"selector": "#pin", "label": "पिन कोड / PIN Code *", "type": "text"},
    {"selector": "#yrs", "label": "राजस्थान में कितने वर्षों से निवास / Years of residence in Rajasthan *", "type": "number"},
    {"selector": "#aad", "label": "आधार संख्या / Aadhaar No.", "type": "text"},
    {"selector": "#mob", "label": "मोबाइल नंबर / Mobile No. *", "type": "text"},
    {"selector": "#em", "label": "ई-मेल / Email", "type": "text"},
    {"selector": "#cap", "label": "कैप्चा / Captcha 7X4QK", "type": "text"},
]}

# The English single-page-app style page (portal/pension.html): coded option values.
PENSION = {"title": "Old Age Pension Application — mock portal", "url": "http://x/portal/pension.html", "fields": [
    {"selector": "[name=applicantName]", "label": "Applicant Name *", "type": "text"},
    {"selector": "[name=districtCode]", "label": "District *", "type": "select", "options": [
        {"value": "0", "label": "--Select District--"}, {"value": "101", "label": "जोधपुर / Jodhpur"},
        {"value": "102", "label": "जयपुर / Jaipur"}]},
    {"selector": "[name=income]", "label": "Annual family income (₹) *", "type": "text"},
    {"selector": "[name=accountNo]", "label": "Bank Account Number *", "type": "text"},
    {"selector": "[name=ifsc]", "label": "IFSC Code *", "type": "text"},
    {"selector": "[name=marital]", "label": "Marital Status *", "type": "radio", "options": [
        {"value": "M", "label": "Married"}, {"value": "W", "label": "Widow / Widower"}]},
]}


def test_known_fields_keep_their_catalog_ids_and_rules():
    page = scan.build_page_form(CAT, DOMICILE)
    f = page["form"]["fields"]
    assert f[:2] == ["applicant_name", "father_name"]
    assert "date_of_birth" in f and "mobile" in f and "gender" in f
    assert page["form"]["service"] == "domicile_certificate"
    assert "residence_proof" in [d["id"] for d in page["form"]["documents"]]


def test_captcha_skipped_and_ids_left_to_the_operator():
    page = scan.build_page_form(CAT, DOMICILE)
    assert any("Captcha" in s for s in page["skipped"])
    assert not any(m["selector"] == "#cap" for m in page["map"].values())
    aad = next(k for k, m in page["map"].items() if m["selector"] == "#aad")
    assert page["map"][aad]["manual_only"] and not page["fields"][aad]["spoken"]
    pen = scan.build_page_form(CAT, PENSION)
    for sel in ("[name=accountNo]", "[name=ifsc]"):
        fid = next(k for k, m in pen["map"].items() if m["selector"] == sel)
        assert pen["map"][fid]["manual_only"]


def test_unknown_fields_get_types_and_hindi_questions():
    page = scan.build_page_form(CAT, DOMICILE)
    by_sel = {m["selector"]: k for k, m in page["map"].items()}
    assert page["fields"][by_sel["#pin"]]["type"] == "pincode"
    assert page["fields"][by_sel["#em"]]["type"] == "email"
    assert page["fields"][by_sel["#yrs"]]["type"] == "integer"
    assert page["fields"][by_sel["#yrs"]]["question"]


def test_page_options_drop_placeholders_and_keep_page_values():
    pen = scan.build_page_form(CAT, PENSION)
    opts = pen["option_lists"]["page:district"]
    assert [o["value"] for o in opts] == ["101", "102"]
    radio = next(k for k, m in pen["map"].items() if m["type"] == "radio")
    assert [o["value"] for o in pen["option_lists"][f"page:{radio}"]] == ["M", "W"]
    # bilingual "A / B" labels: either half is enough when spoken
    assert rules.match_option(pen["option_lists"][f"page:{radio}"], "widow").option["value"] == "W"
    assert rules.match_option(opts, "जोधपुर").option["value"] == "101"


def test_normalise_new_types():
    s = rules.Session()
    page = scan.build_page_form(CAT, DOMICILE)
    scan.apply_page(CAT, s, page)
    cat = scan.catalog_for(CAT, s)
    by_sel = {m["selector"]: k for k, m in page["map"].items()}
    assert rules.normalise(cat, s, by_sel["#pin"], "३४२००१", "voice").ok
    assert not rules.normalise(cat, s, by_sel["#pin"], "042001", "voice").ok
    ok = rules.normalise(cat, s, by_sel["#em"], "sunita at the rate gmail dot com", "voice")
    assert ok.ok and ok.value == "sunita@gmail.com"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.setenv("FORMBOL_EXTRACTOR", "rules")
    import importlib
    import backend.app as appmod
    importlib.reload(appmod)
    return TestClient(appmod.app)


def test_page_api_fills_by_voice_and_follows_dependent_dropdowns(client):
    sid = client.post("/session").json()["session_id"]
    client.post(f"/session/{sid}/consent")
    st = client.post(f"/session/{sid}/page", json=PENSION).json()
    assert st["form"] == "page" and st["page"]["map"]["district"]["selector"] == "[name=districtCode]"
    st = client.post(f"/session/{sid}/turn", data={"text": "सुनीता"}).json()["state"]
    assert st["fields"]["applicant_name"]["display"] == "सुनीता"
    st = client.post(f"/session/{sid}/manual_set", json={"field": "district", "value": "Jaipur"}).json()
    assert st["fields"]["district"]["value"] == "102"
    new = [{"value": "201", "label": "Ajmer"}]
    st = client.post(f"/session/{sid}/page_options", json={"field": "district", "options": new}).json()
    assert not st["fields"]["district"]["ok"]   # Jaipur is no longer on the page's list
    assert client.post(f"/session/{sid}/page_options", json={"field": "nope", "options": []}).status_code == 400


def test_page_with_nothing_fillable_is_refused(client):
    sid = client.post("/session").json()["session_id"]
    bad = {"title": "Login", "fields": [{"selector": "#p", "label": "Password", "type": "password"},
                                        {"selector": "#o", "label": "Enter OTP", "type": "text"}]}
    assert client.post(f"/session/{sid}/page", json=bad).status_code == 422
