"""Turn pipeline with fake providers: rescues, deadline, retries, replay, ordering."""
import asyncio

import pytest

from backend import rules
from backend.pipeline import Pipeline, ReplayStore, RuleExtractor, StageError
from backend.schema import load_catalog

CAT = load_catalog()


def session():
    return rules.Session(consent=True)


class FakeSTT:
    def __init__(self, results):
        self.results, self.calls = list(results), 0

    async def transcribe(self, audio, mime, keyterms, timeout):
        self.calls += 1
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        if r == "STALL":
            await asyncio.sleep(30)
        return r


class FakeLLM:
    name = "fake"

    def __init__(self, results, gate: asyncio.Event | None = None):
        self.results, self.calls, self.gate = list(results), 0, gate

    async def extract(self, catalog, form_id, asked_field, transcript, timeout, context=None):
        self.calls += 1
        if self.gate:
            await self.gate.wait()
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        if r == "STALL":
            await asyncio.sleep(30)
        return r


def run(coro):
    return asyncio.run(coro)


def test_happy_path_sets_asked_field():
    p = Pipeline(CAT, stt=FakeSTT(["सुनीता मेघवाल"]), extractor=FakeLLM([[{"op": "set", "field": "applicant_name", "value": "सुनीता मेघवाल"}]]))
    s = session()
    r = run(p.run_turn(s, audio=b"x"))
    assert r["rescue"] is None and s.values["applicant_name"].display == "सुनीता मेघवाल"


def test_stt_retries_once_then_rescues_with_type_in():
    stt = FakeSTT([StageError("stt", "timeout"), StageError("stt", "timeout")])
    r = run(Pipeline(CAT, stt=stt, extractor=FakeLLM([])).run_turn(session(), audio=b"x"))
    assert stt.calls == 2 and r["rescue"]["stage"] == "stt" and r["rescue"]["type_in"]


def test_empty_transcript_reasks():
    r = run(Pipeline(CAT, stt=FakeSTT([""]), extractor=FakeLLM([])).run_turn(session(), audio=b"x"))
    assert r["rescue"]["detail"] == "empty"


def test_invalid_json_retried_once_then_rescue():
    llm = FakeLLM([StageError("llm", "invalid_json"), StageError("llm", "invalid_json")])
    r = run(Pipeline(CAT, stt=FakeSTT(["x"]), extractor=llm).run_turn(session(), audio=b"x"))
    assert llm.calls == 2 and r["rescue"]["stage"] == "llm"


def test_refusal_is_not_retried():
    llm = FakeLLM([StageError("llm", "refusal")])
    r = run(Pipeline(CAT, stt=FakeSTT(["x"]), extractor=llm).run_turn(session(), audio=b"x"))
    assert llm.calls == 1 and r["rescue"]["detail"] == "refusal"


def test_turn_deadline_caps_dead_air():
    p = Pipeline(CAT, stt=FakeSTT(["STALL"]), extractor=FakeLLM([]), deadline_s=0.3)
    r = run(p.run_turn(session(), audio=b"x"))
    assert r["rescue"]["detail"] == "deadline" and r["timings"]["total_ms"] < 1000


def test_typed_text_skips_stt():
    stt = FakeSTT([])
    p = Pipeline(CAT, stt=stt, extractor=RuleExtractor())
    s = session()
    run(p.run_turn(s, text="सुनीता"))
    assert stt.calls == 0 and s.values["applicant_name"].display == "सुनीता"


def test_yes_no_handled_without_llm():
    llm = FakeLLM([])
    s = session()
    rules.apply_ops(CAT, s, [{"op": "set", "field": "caste", "value": "मेघवाड़"}])
    r = run(Pipeline(CAT, stt=FakeSTT(["हाँ"]), extractor=llm).run_turn(s, audio=b"x"))
    assert llm.calls == 0 and r["handled"]["handled"] == "confirm_yes" and s.values["caste"].ok


def test_rule_extractor_correction_targets_named_field():
    s = session()
    p = Pipeline(CAT, extractor=RuleExtractor())
    run(p.run_turn(s, text="सुनीता"))
    run(p.run_turn(s, text="रमेश"))
    run(p.run_turn(s, text="पिता का नाम रमेश नहीं, रामेश्वर"))
    assert s.values["father_name"].display == "रामेश्वर" and s.values["applicant_name"].display == "सुनीता"


def test_replay_records_then_serves_without_network(tmp_path):
    store = ReplayStore(tmp_path / "replay.json")
    live = Pipeline(CAT, stt=FakeSTT(["सुनीता"]), extractor=FakeLLM([[{"op": "set", "field": "applicant_name", "value": "सुनीता"}]]), replay=store)
    run(live.run_turn(session(), audio=b"clip-1"))
    offline = Pipeline(CAT, stt=None, extractor=FakeLLM([]), replay=ReplayStore(tmp_path / "replay.json"), replay_only=True)
    s = session()
    r = run(offline.run_turn(s, audio=b"clip-1"))
    assert r["rescue"] is None and s.values["applicant_name"].display == "सुनीता"
    miss = run(offline.run_turn(session(), audio=b"unknown"))
    assert miss["rescue"]["stage"] == "replay"


def test_turns_apply_in_order_under_a_lock():
    """EDGE-1: turn 2 waits while turn 1's LLM call is paused."""
    async def scenario():
        gate = asyncio.Event()
        llm = FakeLLM([[{"op": "set", "field": "applicant_name", "value": "पहला"}],
                       [{"op": "correct", "field": "applicant_name", "value": "दूसरा"}]], gate=gate)
        p = Pipeline(CAT, stt=FakeSTT(["a", "b"]), extractor=llm)
        s, lock = session(), asyncio.Lock()

        async def turn(audio):
            async with lock:
                return await p.run_turn(s, audio=audio)
        t1 = asyncio.create_task(turn(b"1"))
        await asyncio.sleep(0.05)
        t2 = asyncio.create_task(turn(b"2"))
        await asyncio.sleep(0.05)
        assert llm.calls == 1  # turn 2 has not started
        gate.set()
        await asyncio.gather(t1, t2)
        return s
    s = run(scenario())
    assert s.values["applicant_name"].display == "दूसरा"


def test_rule_extractor_takes_several_fields_in_one_answer():
    import asyncio
    from backend.pipeline import Pipeline
    cat = load_catalog()
    p, s = Pipeline(cat), rules.Session()
    s.consent = True
    asyncio.run(p.run_turn(s, text="नाम सुनीता है, पिता का नाम रमेश, मोबाइल 98765 43210 और जिला जोधपुर"))
    asyncio.run(p.run_turn(s, text="गाँव खेड़ापा, पिता का नाम रमेश नहीं, रामेश्वर"))
    got = {k: v.display for k, v in s.values.items()}
    assert got["applicant_name"] == "सुनीता" and got["father_name"] == "रामेश्वर"
    assert got["mobile"] == "9876543210" and got["village_ward"] == "खेड़ापा" and s.values["district"].ok
