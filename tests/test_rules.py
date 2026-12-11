"""Deterministic form logic: ownership, matcher, validators, documents, risks."""
from datetime import date

import pytest

from backend import rules
from backend.schema import load_catalog

CAT = load_catalog()


def fresh(form="caste_certificate"):
    s = rules.Session(consent=True)
    s.active_form = form
    return s


# --- match_option (QUAL-2) -------------------------------------------------

@pytest.mark.parametrize("list_name,spoken,status,value", [
    ("caste", "मेघवाल", "exact", "MEGHWAL"),
    ("caste", "मेरी जाति मेघवाल है", "exact", "MEGHWAL"),
    ("caste", "meghwal", "exact", "MEGHWAL"),
    ("caste", "मेघवाड़", "suggest", "MEGHWAL"),          # spoken variant -> official entry, needs confirm
    ("caste", "मेघवंशी", "exact", "MEGHWANSHI"),         # near-miss pair must not be confused
    ("caste", "कलाकार", "none", None),
    ("district", "जोधपुर", "exact", "JODHPUR"),
    ("income_source", "खेती बाड़ी करते हैं", "exact", "AGRICULTURE"),
    ("gender", "महिला", "exact", "F"),
])
def test_match_option(list_name, spoken, status, value):
    m = rules.match_option(CAT.option_lists[list_name], spoken)
    assert m.status == status
    if value:
        assert m.option["value"] == value


def test_fuzzy_needs_a_clear_margin():
    opts = [{"value": "A", "label": "रामपुरा", "variants": []}, {"value": "B", "label": "रामपुरी", "variants": []}]
    assert rules.match_option(opts, "रामपुर").status == "none"


# --- validators (QUAL-1) ---------------------------------------------------

@pytest.mark.parametrize("raw,ok,value", [
    ("1998-08-14", True, "14/08/1998"),
    ("14/08/1998", True, "14/08/1998"),
    ("१४/०८/१९९८", True, "14/08/1998"),
    ("1998-02-30", False, None),
    ("2099-01-01", False, None),
])
def test_dates(raw, ok, value):
    got, reason = rules.parse_date(raw, today=date(2026, 11, 28))
    assert (got is not None) == ok
    if value:
        assert got == value


@pytest.mark.parametrize("raw,ok", [("98290 12345", True), ("+91 9829012345", True), ("982901234", False), ("5829012345", False)])
def test_mobile(raw, ok):
    assert rules.normalise(CAT, fresh(), "mobile", raw, "voice").ok is ok


def test_income_integer_and_failure_is_visible():
    s = fresh("income_certificate")
    assert rules.normalise(CAT, s, "annual_income", "150000", "voice").ok
    bad = rules.normalise(CAT, s, "annual_income", "डेढ़ लाख", "voice")  # LLM should have converted
    assert not bad.ok and bad.reason == "invalid_number"


def test_tehsil_filtered_by_district():
    s = fresh()
    rules.apply_ops(CAT, s, [{"op": "set", "field": "district", "value": "जयपुर"}])
    rules.apply_ops(CAT, s, [{"op": "set", "field": "tehsil", "value": "लूणी"}])  # Luni is in Jodhpur
    assert not s.values["tehsil"].ok
    rules.apply_ops(CAT, s, [{"op": "correct", "field": "district", "value": "जोधपुर"}])
    assert s.values["tehsil"].ok and s.values["tehsil"].value == "LUNI"  # re-checked when parent changes


# --- ownership (ARCH-1) ------------------------------------------------------

def test_correction_changes_exactly_one_field():
    s = fresh()
    rules.apply_ops(CAT, s, [{"op": "set", "field": "applicant_name", "value": "सुनीता"},
                             {"op": "set", "field": "father_name", "value": "रमेश"}])
    before = {k: v.display for k, v in s.values.items()}
    applied, _ = rules.apply_ops(CAT, s, [{"op": "correct", "field": "father_name", "value": "रामेश्वर"}])
    after = {k: v.display for k, v in s.values.items()}
    assert [a["field"] for a in applied] == ["father_name"]
    assert after == {**before, "father_name": "रामेश्वर"}
    assert applied[0]["old"] == "रमेश"


def test_operator_value_wins_over_voice_set_but_not_spoken_correction():
    s = fresh()
    rules.manual_set(CAT, s, "father_name", "रामेश्वर")
    _, rejected = rules.apply_ops(CAT, s, [{"op": "set", "field": "father_name", "value": "रमेश"}])
    assert rejected[0]["why"] == "operator_value_kept" and s.values["father_name"].display == "रामेश्वर"
    rules.apply_ops(CAT, s, [{"op": "correct", "field": "father_name", "value": "रामेश्वरलाल"}])
    assert s.values["father_name"].display == "रामेश्वरलाल" and s.values["father_name"].source == "voice"


def test_correction_on_empty_field_sets_it():
    s = fresh()
    applied, _ = rules.apply_ops(CAT, s, [{"op": "correct", "field": "mother_name", "value": "कमला"}])
    assert applied[0]["kind"] == "set" and s.values["mother_name"].display == "कमला"


def test_ids_and_unknown_fields_are_rejected():
    s = fresh()
    _, rejected = rules.apply_ops(CAT, s, [{"op": "set", "field": "jan_aadhaar_no", "value": "1234567890"},
                                           {"op": "set", "field": "annual_income", "value": "5"},  # not on caste form
                                           {"op": "drop_table", "field": "caste", "value": "x"}])
    assert [r["why"] for r in rejected] == ["not_spoken_field", "unknown_field_or_op", "unknown_field_or_op"]
    assert s.values == {}


# --- confirm flow + risks + documents (RISK-1, OV-9) --------------------------

def test_caste_variant_confirm_then_document_chain():
    s = fresh()
    rules.apply_ops(CAT, s, [{"op": "set", "field": "caste", "value": "मेघवाड़"}])
    q = rules.next_question(CAT, s)
    assert q["kind"] == "confirm" and "मेघवाल" in q["text"]
    assert "caste_unconfirmed" in {r["id"] for r in rules.compute_risks(CAT, s, s.active_form)}
    assert rules.resolve_yes_no(CAT, s, "हाँ जी")["handled"] == "confirm_yes"
    risks = {r["id"]: r for r in rules.compute_risks(CAT, s, s.active_form)}
    father = risks["missing_doc:caste_proof"]
    assert father["chain"] == ["मेघवाड़", "मेघवाल", "SC", "अपनी या पिता की जाति का प्रमाण, जैसे जमाबंदी या पट्टा जिसमें जाति लिखी हो (अगर ऑनलाइन नहीं है)"]


def test_caste_not_in_list_is_a_risk_and_no_father_doc_without_category():
    s = fresh()
    rules.apply_ops(CAT, s, [{"op": "set", "field": "caste", "value": "कलाकार"}])
    ids = {r["id"] for r in rules.compute_risks(CAT, s, s.active_form)}
    assert "caste_not_in_list" in ids and "missing_doc:caste_proof" not in ids


def test_override_clears_risk_per_form_and_docs_are_shared():
    s = fresh()
    s.overrides["caste_certificate"] = {"missing_doc:affidavit": "doc_tomorrow"}
    s.docs_ticked.add("aadhaar")
    ids = {r["id"] for r in rules.compute_risks(CAT, s, "caste_certificate")}
    assert "missing_doc:affidavit" not in ids and "missing_doc:aadhaar" not in ids
    ids_income = {r["id"] for r in rules.compute_risks(CAT, s, "income_certificate")}
    assert "missing_doc:affidavit" in ids_income and "missing_doc:aadhaar" not in ids_income


def test_next_form_offer_and_shared_fields_carry_over():
    s = fresh()
    for fid, val in [("applicant_name", "सुनीता"), ("father_name", "रामेश्वर"), ("gender", "महिला"),
                     ("date_of_birth", "1998-08-14"), ("caste", "मेघवाल"), ("village_ward", "खेजड़ली"),
                     ("district", "जोधपुर"), ("tehsil", "लूणी"), ("mother_name", "कमला"), ("mobile", "9829012345")]:
        rules.apply_ops(CAT, s, [{"op": "set", "field": fid, "value": val}])
    q = rules.next_question(CAT, s)
    assert q["kind"] == "next_form"
    assert rules.resolve_yes_no(CAT, s, "हाँ")["handled"] == "open_next_form"
    assert s.active_form == "income_certificate"
    q2 = rules.next_question(CAT, s)
    assert q2["field"] == "annual_income"  # only income questions remain
    st = rules.state_for(CAT, s)
    assert st["stats"]["spoken_total"] == 11 and st["stats"]["fields_by_voice"] == 9
