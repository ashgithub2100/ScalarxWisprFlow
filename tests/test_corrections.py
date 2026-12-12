"""Corrections go to the field the speaker means, never into the next empty field.

Reported Dec 12: re-saying or retyping a name filled the NEXT field instead of fixing
the one already filled.
"""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from backend import rules, scan
from backend.pipeline import ClaudeExtractor, Pipeline, RuleExtractor
from backend.schema import load_catalog

CAT = load_catalog()


def run(coro):
    return asyncio.run(coro)


def filled(*answers):
    """Session after answering the first questions by voice, in order (rule extractor)."""
    s, p = rules.Session(consent=True), Pipeline(CAT, extractor=RuleExtractor())
    for a in answers:
        run(p.run_turn(s, text=a))
    return s, p


def shown(s):
    return {k: v.display for k, v in s.values.items()}


def test_old_value_nahin_new_value_fixes_that_field_not_the_next():
    s, p = filled("सुनीता", "रमेश")                       # next question: mother's name
    run(p.run_turn(s, text="रमेश नहीं, रामेश्वर"))
    assert shown(s) == {"applicant_name": "सुनीता", "father_name": "रामेश्वर"}


def test_correction_without_field_name_or_old_value_fixes_the_previous_field():
    s, p = filled("सुनीता", "रमेश", "कमला")
    run(p.run_turn(s, text="गलत, कमला देवी"))
    assert shown(s)["mother_name"] == "कमला देवी" and "gender" not in s.values


@pytest.mark.parametrize("said", ["नाम गलत है, सुनीता शर्मा", "नाम सुनीता शर्मा", "आवेदक का नाम सुनीता शर्मा",
                                  "सुनीता नहीं, सुनीता शर्मा", "नाम ठीक करो सुनीता शर्मा"])
def test_naming_a_filled_field_again_replaces_it(said):
    s, p = filled("सुनीता", "रमेश")
    run(p.run_turn(s, text=said))
    assert shown(s) == {"applicant_name": "सुनीता शर्मा", "father_name": "रमेश"}


def test_re_saying_a_field_the_operator_typed_replaces_it():
    s, p = filled("सुनीता")
    rules.manual_set(CAT, s, "father_name", "रमेश")
    run(p.run_turn(s, text="पिता का नाम रामेश्वर"))
    assert shown(s)["father_name"] == "रामेश्वर" and "mother_name" not in s.values


def test_correction_after_the_form_is_complete_is_not_taken_as_no_to_the_next_form():
    s = rules.Session(consent=True)
    for fid in CAT.spoken_fields(s.active_form):
        s.values[fid] = rules.FieldValue("x", "रमेश" if fid == "father_name" else "x", "voice", True)
    assert rules.next_question(CAT, s)["kind"] == "next_form"   # FormBol now offers the next form
    r = run(Pipeline(CAT, extractor=RuleExtractor()).run_turn(s, text="रमेश नहीं, रामेश्वर"))
    assert r["handled"] is None and shown(s)["father_name"] == "रामेश्वर"


def test_plain_yes_and_no_still_answer_the_question():
    s = rules.Session(consent=True)
    rules.apply_ops(CAT, s, [{"op": "set", "field": "caste", "value": "मेघवाड़"}])
    assert rules.resolve_yes_no(CAT, s, "नहीं जी")["handled"] == "confirm_no"
    s.awaiting_next_form = True
    assert rules.resolve_yes_no(CAT, s, "हाँ जी भर दीजिए")["handled"] == "open_next_form"


def test_several_fields_in_one_breath_still_work_with_a_correction_in_it():
    s, p = filled("नाम सुनीता है, पिता का नाम रमेश, मोबाइल 98765 43210")
    run(p.run_turn(s, text="गाँव खेड़ापा, रमेश नहीं, रामेश्वर"))
    got = shown(s)
    assert got["father_name"] == "रामेश्वर" and got["village_ward"] == "खेड़ापा" and got["applicant_name"] == "सुनीता"


class _Client:
    """Stands in for anthropic.AsyncAnthropic and records what FormBol sends."""

    def __init__(self, ops):
        self.ops, self.sent = ops, None
        self.messages = self

    def with_options(self, **_):
        return self

    async def create(self, **kw):
        self.sent = kw

        class B:
            type, text = "text", json.dumps({"ops": self.ops})

        class R:
            stop_reason, content = "end_turn", [B()]
        return R()


def test_claude_is_shown_what_is_already_on_the_form_and_the_last_field():
    client = _Client([{"op": "correct", "field": "father_name", "value": "रामेश्वर"}])
    s = rules.Session(consent=True)
    rules.apply_ops(CAT, s, [{"op": "set", "field": "applicant_name", "value": "सुनीता"}])
    rules.apply_ops(CAT, s, [{"op": "set", "field": "father_name", "value": "रमेश"}])
    run(Pipeline(CAT, extractor=ClaudeExtractor(client=client)).run_turn(s, text="रमेश नहीं रामेश्वर"))
    sent = json.loads(client.sent["messages"][0]["content"])
    assert sent["already_filled"] == {"applicant_name": "सुनीता", "father_name": "रमेश"}
    assert sent["last_filled"] == "father_name" and sent["asked_field"] == "mother_name"
    assert "already_filled" in client.sent["system"] and "last_filled" in client.sent["system"]
    assert s.values["father_name"].display == "रामेश्वर" and "mother_name" not in s.values


# ---------------------------------------------------------------------------
# Reading what is already typed on the page (page mode)
# ---------------------------------------------------------------------------

PREFILLED = {"title": "Scholarship application", "url": "http://x/portal/scholarship.html", "fields": [
    {"selector": "#n", "label": "Student Name", "type": "text", "value": "सुनीता शर्मा"},
    {"selector": "#f", "label": "Father's Name", "type": "text", "value": "रमेश"},
    {"selector": "#m", "label": "Mother's Name", "type": "text", "value": ""},
    {"selector": "#aad", "label": "Aadhaar No.", "type": "text", "value": "123456789012"},
    {"selector": "#g", "label": "Gender", "type": "select", "value": "F", "options": [
        {"value": "", "label": "-- Select --"}, {"value": "M", "label": "Male"}, {"value": "F", "label": "Female"}]},
]}


def test_page_mode_reads_values_already_on_the_page():
    s = rules.Session(consent=True)
    scan.apply_page(CAT, s, scan.build_page_form(CAT, PREFILLED))
    got = {k: (v.display, v.source) for k, v in s.values.items()}
    assert got["applicant_name"] == ("सुनीता शर्मा", "operator") and got["father_name"] == ("रमेश", "operator")
    assert s.values["gender"].value == "F" and s.values["gender"].ok
    assert not any(v.raw == "123456789012" for v in s.values.values())     # ID numbers are never taken
    assert rules.next_question(scan.catalog_for(CAT, s), s)["field"] == "mother_name"


def test_page_mode_answer_goes_to_the_empty_field_and_a_correction_to_the_filled_one():
    s = rules.Session(consent=True)
    scan.apply_page(CAT, s, scan.build_page_form(CAT, PREFILLED))
    p = Pipeline(CAT, extractor=RuleExtractor())
    cat = scan.catalog_for(CAT, s)
    run(p.run_turn(s, text="कमला", catalog=cat))
    run(p.run_turn(s, text="पिता का नाम रामेश्वर", catalog=cat))
    assert shown(s)["mother_name"] == "कमला" and shown(s)["father_name"] == "रामेश्वर"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.setenv("FORMBOL_EXTRACTOR", "rules")
    import importlib
    import backend.app as appmod
    importlib.reload(appmod)
    return TestClient(appmod.app)


def test_page_api_reads_values_and_a_typed_correction_fixes_the_filled_field(client):
    sid = client.post("/session").json()["session_id"]
    client.post(f"/session/{sid}/consent")
    st = client.post(f"/session/{sid}/page", json=PREFILLED).json()
    assert st["fields"]["applicant_name"]["display"] == "सुनीता शर्मा" and st["question"]["field"] == "mother_name"
    st = client.post(f"/session/{sid}/turn", data={"text": "रमेश नहीं, रामेश्वर"}).json()["state"]
    assert st["fields"]["father_name"]["display"] == "रामेश्वर" and "mother_name" not in st["fields"]
