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


def test_offline_rules_fill_only_answers_not_questions_or_chatter(client):
    sid = client.post("/session").json()["session_id"]
    client.post(f"/session/{sid}/consent")
    client.post(f"/session/{sid}/page", json=PENSION)
    turn = lambda t: client.post(f"/session/{sid}/turn", data={"text": t}).json()["state"]
    # the operator asking, or a bare "हाँ जी", fills nothing
    for said in ("आपका नाम क्या है?", "अच्छा बताइए आपका नाम", "हाँ जी"):
        assert not turn(said)["fields"].get("applicant_name", {}).get("display")
    st = turn("जी, इनका नाम सुनीता शर्मा है")
    assert st["fields"]["applicant_name"]["display"] == "सुनीता शर्मा"
    st = turn("अच्छा जोधपुर")
    assert st["fields"]["district"]["value"] == "101"
    st = turn("आपकी सालाना आमदनी कितनी है")
    assert not st["fields"].get("annual_income", {}).get("display")
    # "नहीं" ending an answer is not a correction (it once left "ं" in the field filled last)
    st = turn("कुछ ज़्यादा नहीं")
    assert st["fields"]["district"]["value"] == "101" and st["fields"]["applicant_name"]["display"] == "सुनीता शर्मा"


# portal/anyform.html as the extension reads it: a web component, custom dropdowns, a type-ahead box,
# a rich-text box, and part of the form in an iframe (its fields carry that frame's address).
TOP, FAMILY = "http://x/portal/anyform.html", "http://x/portal/anyform-family.html"
STEP1 = {"title": "Ration Card Update — mock portal", "url": TOP, "fields": [
    {"selector": "fb-field >>> #i", "label": "Applicant name (head of family) *", "type": "text", "frame": TOP},
    {"selector": "[name=relName]", "label": "Father's / Husband's name *", "type": "text", "frame": TOP},
    {"selector": "#gender", "label": "Gender *", "type": "combo", "frame": TOP, "options": [
        {"value": "महिला / Female", "label": "महिला / Female"}, {"value": "पुरुष / Male", "label": "पुरुष / Male"}]},
    {"selector": "#dist", "label": "District *", "type": "select", "frame": TOP, "options": [
        {"value": "", "label": "Select district"}, {"value": "JDH", "label": "जोधपुर / Jodhpur"}]},
]}
STEP2 = {"title": "Ration Card Update — mock portal", "url": TOP, "fields": [
    {"selector": "#village", "label": "Village *", "type": "combo", "frame": TOP},
    {"selector": "body > div:nth-of-type(1)", "label": "Full address *", "type": "editable", "frame": TOP},
    {"selector": "[name=mob]", "label": "Mobile number *", "type": "tel", "frame": TOP},
    {"selector": "[name=rationNo]", "label": "Ration card number", "type": "text", "frame": TOP},
    {"selector": "#mName", "label": "Mother's name", "type": "text", "frame": FAMILY},
    {"selector": "#members", "label": "Number of family members", "type": "number", "frame": FAMILY},
    {"selector": "#size", "label": "Number of family members", "type": "number", "frame": FAMILY},
]}


def test_custom_widgets_frames_and_shadow_fields():
    s1, s2 = scan.build_page_form(CAT, STEP1), scan.build_page_form(CAT, STEP2)
    assert s1["map"]["applicant_name"]["selector"] == "fb-field >>> #i"        # web component field, known id
    assert s1["map"]["gender"]["type"] == "combo"                              # custom dropdown that listed options
    assert s1["fields"]["gender"]["type"] == "select"
    assert rules.match_option(s1["option_lists"]["page:gender"], "महिला").option["value"] == "महिला / Female"
    assert s2["map"]["village_ward"]["type"] == "combo"                        # type-ahead box with no list yet: typed
    assert s2["fields"]["village_ward"]["type"] == "text" and "options" not in s2["fields"]["village_ward"]
    addr = next(k for k, m in s2["map"].items() if m["type"] == "editable")
    assert s2["fields"][addr]["type"] == "free_text" and s2["fields"][addr]["question"]
    assert s2["map"]["mother_name"]["frame"] == FAMILY and s2["map"]["mobile"]["frame"] == TOP
    ration = next(k for k, m in s2["map"].items() if m["selector"] == "[name=rationNo]")
    assert s2["map"][ration]["manual_only"] and not s2["fields"][ration]["spoken"]   # ID number: operator types it


def test_unknown_field_ids_stay_the_same_when_the_page_is_read_again():
    a, b = scan.build_page_form(CAT, STEP2), scan.build_page_form(CAT, {**STEP2, "fields": STEP2["fields"][::-1]})
    by_sel = lambda p: {m["selector"]: k for k, m in p["map"].items()}
    assert by_sel(a)["#members"].startswith("pg_")
    assert by_sel(a)["#members"] != by_sel(a)["#size"]                        # same label twice: two fields
    assert by_sel(a)["body > div:nth-of-type(1)"] == by_sel(b)["body > div:nth-of-type(1)"]


def test_a_known_dropdown_shown_as_a_type_ahead_box_is_typed_not_matched():
    page = scan.build_page_form(CAT, {"url": TOP, "fields": [
        {"selector": "#d", "label": "District", "type": "combo"}, {"selector": "#n", "label": "Name", "type": "text"}]})
    assert page["fields"]["district"]["type"] == "text" and page["map"]["district"]["type"] == "combo"


def test_next_step_keeps_answers_and_a_same_read_changes_nothing(client, monkeypatch):
    import backend.app as appmod
    asked = []

    async def questions(labels, timeout=6.0):
        asked.append(sorted(labels.values()))
        return {f: f"{label} बताइए?" for f, label in labels.items()}
    monkeypatch.setattr(appmod.pipeline.extractor, "questions", questions, raising=False)
    sid = client.post("/session").json()["session_id"]
    client.post(f"/session/{sid}/consent")
    st = client.post(f"/session/{sid}/page", json=STEP1).json()
    st = client.post(f"/session/{sid}/turn", data={"text": "सुनीता"}).json()["state"]
    assert st["fields"]["applicant_name"]["display"] == "सुनीता"
    assert client.post(f"/session/{sid}/page", json=STEP1).json()["fields"]["applicant_name"]["display"] == "सुनीता"
    st = client.post(f"/session/{sid}/page", json=STEP2).json()               # next step of the form
    assert st["page"]["map"]["mother_name"]["frame"] == FAMILY
    assert len(asked) == 1 and "Full address" in asked[0]                     # English labels: questions written once
    client.post(f"/session/{sid}/page", json=STEP2)                           # same form read again
    less = client.post(f"/session/{sid}/page", json={**STEP2, "fields": STEP2["fields"][:-1]}).json()
    assert less["form"] == "page" and len(asked) == 1                         # questions for these labels kept
    back = client.post(f"/session/{sid}/page", json=STEP1).json()             # operator goes back to step 1
    assert back["fields"]["applicant_name"]["display"] == "सुनीता"            # the answer is still there


def test_page_with_nothing_fillable_is_refused(client):
    sid = client.post("/session").json()["session_id"]
    bad = {"title": "Login", "fields": [{"selector": "#p", "label": "Password", "type": "password"},
                                        {"selector": "#o", "label": "Enter OTP", "type": "text"}]}
    assert client.post(f"/session/{sid}/page", json=bad).status_code == 422
