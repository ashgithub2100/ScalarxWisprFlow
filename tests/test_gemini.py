"""Gemini as the extractor (GEMINI_API_KEY): the same jobs as Claude, through Google's client."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from backend import rules
from backend.pipeline import GeminiExtractor, Pipeline, StageError
from backend.schema import load_catalog

CAT = load_catalog()
JPEG = b"\xff\xd8\xff" + b"x" * 100


def fake_client(reply: str | None, sent: list, finish="STOP"):
    """Stands in for google.genai.Client: records each request, answers with reply."""
    async def generate_content(model, contents, config):
        sent.append({"model": model, "contents": contents, "config": config})
        return SimpleNamespace(text=reply, candidates=[SimpleNamespace(finish_reason=finish)])
    return SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))


def test_gemini_pulls_the_answer_out_of_a_sentence_and_fills_it():
    sent = []
    reply = json.dumps({"ops": [{"op": "set", "field": "applicant_name", "value": "सुनीता शर्मा"}]})
    ext = GeminiExtractor("k", client=fake_client(reply, sent))
    s = rules.Session()
    run = asyncio.run(Pipeline(CAT, extractor=ext).run_turn(s, text="जी मेरा नाम तो सुनीता शर्मा है और"))
    assert s.values["applicant_name"].display == "सुनीता शर्मा"
    req = sent[0]
    assert req["model"] == "gemini-3.5-flash-lite"
    assert json.loads(req["contents"])["transcript"] == "जी मेरा नाम तो सुनीता शर्मा है और"
    cfg = req["config"]
    assert cfg.response_mime_type == "application/json" and "applicant_name" in json.dumps(cfg.response_json_schema)
    assert "jan_aadhaar_no" not in cfg.system_instruction   # ID numbers are never offered to the model


def test_gemini_reads_a_document_photo_and_only_sets():
    sent = []
    reply = json.dumps({"ops": [{"op": "set", "field": "applicant_name", "value": "सुनीता"},
                                {"op": "correct", "field": "father_name", "value": "x"}]})
    ops = asyncio.run(GeminiExtractor("k", client=fake_client(reply, sent))
                      .read_document(CAT, "caste_certificate", JPEG, "image/jpeg"))
    assert ops == [{"op": "set", "field": "applicant_name", "value": "सुनीता"}]
    part = sent[0]["contents"][0]
    assert part.inline_data.mime_type == "image/jpeg" and part.inline_data.data == JPEG


def test_gemini_blocked_or_broken_replies_become_stage_errors():
    ext = GeminiExtractor("k", client=fake_client(None, [], finish="SAFETY"))
    with pytest.raises(StageError) as e:
        asyncio.run(ext.extract(CAT, "caste_certificate", "applicant_name", "सुनीता", 5.0))
    assert e.value.detail == "refusal"
    ext = GeminiExtractor("k", client=fake_client("not json", []))
    with pytest.raises(StageError) as e:
        asyncio.run(ext.extract(CAT, "caste_certificate", "applicant_name", "सुनीता", 5.0))
    assert e.value.detail == "invalid_json"


def test_gemini_writes_questions_and_finds_a_citizens_service():
    q = GeminiExtractor("k", client=fake_client(json.dumps({"questions": [{"id": "pg_1", "question": "आपकी उम्र?"}]}), []))
    assert asyncio.run(q.questions({"pg_1": "Age"})) == {"pg_1": "आपकी उम्र?"}
    n = GeminiExtractor("k", client=fake_client(json.dumps({"service": "caste_certificate"}), []))
    assert asyncio.run(n.need("जाति प्रमाण पत्र चाहिए", {"caste_certificate": "जाति"})) == "caste_certificate"
    bad = GeminiExtractor("k", client=fake_client(None, []))
    assert asyncio.run(bad.questions({"pg_1": "Age"})) == {} and asyncio.run(bad.need("x", {"a": "b"})) is None


def test_server_picks_gemini_when_only_its_key_is_set(monkeypatch):
    import importlib
    import backend.app as appmod
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("FORMBOL_EXTRACTOR", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    importlib.reload(appmod)
    assert appmod.pipeline.extractor.name == "gemini"
    monkeypatch.undo()
    importlib.reload(appmod)   # leave the app as the other tests expect it
