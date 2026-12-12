"""Deterministic form logic: value ownership, normalisation, option matching,
document rules, rejection risks and the next question.

Nothing here calls a network service. The LLM only proposes ops; this module
decides what actually lands in the form (ARCH-1, QUAL-1, QUAL-2, RISK-1).

Field value ownership:
    voice    -> may be replaced by a later voice set, a voice correction or a refill
    operator -> typed on the page by the operator; only an explicit spoken
                correction ("X नहीं, Y") replaces it
"""
from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime

from rapidfuzz import fuzz
from indic_transliteration import sanscript
from indic_transliteration.sanscript import transliterate

from .schema import Catalog

FUZZY_MIN_SCORE = 75
FUZZY_MIN_MARGIN = 8
YES_WORDS = {"हाँ", "हां", "हा", "जी", "जी हाँ", "हाँ जी", "सही", "ठीक", "haan", "han", "ha", "yes", "sahi", "theek"}
NO_WORDS = {"नहीं", "नही", "ना", "गलत", "nahi", "nahin", "na", "no", "galat"}
# words that can sit around a plain yes/no ("हाँ जी, भर दीजिए"); anything else means it is not a plain yes/no
FILLER_WORDS = {"है", "हैं", "जी", "बिल्कुल", "करो", "करें", "कीजिए", "कर", "दो", "दीजिए", "दें", "भर", "भरो",
                "बना", "बनाओ", "खोलो", "खोलिए", "भाई", "ok", "okay", "please", "ji", "hai"}
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_PUNCT = re.compile(r"[^\w\sऀ-ॿ]")


# ---------------------------------------------------------------------------
# Session state
# ---------------------------------------------------------------------------

@dataclass
class FieldValue:
    value: str            # canonical value (option value, DD/MM/YYYY, digits...)
    display: str          # what the operator sees
    source: str           # "voice" | "operator"
    ok: bool              # passed deterministic checks (CONF-1)
    reason: str = ""      # why not ok: invalid_date, not_in_list, confirm...
    raw: str = ""         # what was heard or typed


@dataclass
class Session:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    consent: bool = False
    active_form: str = "caste_certificate"
    values: dict[str, FieldValue] = field(default_factory=dict)
    docs_ticked: set[str] = field(default_factory=set)               # shared across forms
    overrides: dict[str, dict[str, str]] = field(default_factory=dict)  # form -> risk id -> reason
    pending_confirm: dict | None = None                              # {"field", "option"}
    awaiting_next_form: bool = False
    declined_next_form: bool = False
    risks_seen: set[str] = field(default_factory=set)
    started_at: float | None = None
    last_seen: float = field(default_factory=time.time)
    turns: list[dict] = field(default_factory=list)                  # last few turns for the panel
    page: dict | None = None                                         # page mode: the form read off any page (scan.py)
    photos: int = 0                                                  # document photos read (the panel watches it)
    last_field: str | None = None                                    # the field filled most recently (a bare correction fixes it)

    def touch(self) -> None:
        self.last_seen = time.time()


# ---------------------------------------------------------------------------
# Option matching (QUAL-2): caste, tehsil, district, income_source, gender
# ---------------------------------------------------------------------------

def _norm(text: str) -> str:
    text = _PUNCT.sub(" ", text or "").lower()
    return re.sub(r"\s+", " ", text).strip()


def _latin(text: str, keep_length: bool = False) -> str:
    """Devanagari -> ITRANS letters. keep_length keeps ITRANS case (A vs a = long
    vs short vowel); use it only when comparing Devanagari with Devanagari."""
    text = _norm(text)
    if _DEVANAGARI.search(text):
        text = transliterate(text, sanscript.DEVANAGARI, sanscript.ITRANS)
        if not keep_length:
            text = text.lower()
        return re.sub(r"[^A-Za-z]", "", text)
    return re.sub(r"[^a-z]", "", text.lower())


def _similarity(said: str, variant: str) -> float:
    both_devanagari = bool(_DEVANAGARI.search(said)) and bool(_DEVANAGARI.search(variant))
    a, b = _latin(said, both_devanagari), _latin(variant, both_devanagari)
    return fuzz.ratio(a, b) if a and b else 0.0


@dataclass
class Match:
    status: str                 # "exact" | "suggest" | "none"
    option: dict | None = None
    score: float = 0.0
    second: float = 0.0


def match_option(options: list[dict], spoken: str) -> Match:
    """Exact variant lookup first, then a fuzzy match only when it is clearly ahead."""
    said = _norm(spoken)
    if not said:
        return Match("none")
    said_tokens = set(said.split())
    said_latin = _latin(said)
    for opt in options:
        for variant in [opt["label"], opt["value"], *opt.get("variants", [])]:
            v = _norm(variant)
            if not v:
                continue
            if said == v or (" " not in v and v in said_tokens) or (" " in v and v in said):
                return Match("exact", opt, 100.0)
            # cross-script only ("meghwal" typed vs "मेघवाल"): lower-cased
            # transliteration drops vowel length, so same-script pairs use _norm above
            cross_script = bool(_DEVANAGARI.search(said)) != bool(_DEVANAGARI.search(v))
            if cross_script and said_latin and said_latin == _latin(v):
                return Match("exact", opt, 100.0)
    scored = []
    for opt in options:
        best = max((_similarity(said, _norm(v)) for v in [opt["label"], *opt.get("variants", [])]), default=0.0)
        scored.append((best, opt))
    scored.sort(key=lambda s: s[0], reverse=True)
    if not scored:
        return Match("none")
    top, opt = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0.0
    if top >= FUZZY_MIN_SCORE and top - second >= FUZZY_MIN_MARGIN:
        return Match("suggest", opt, top, second)
    return Match("none", opt if top >= FUZZY_MIN_SCORE else None, top, second)


# ---------------------------------------------------------------------------
# Normalisation + validators (QUAL-1, CONF-1)
# ---------------------------------------------------------------------------

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def _digits(text: str) -> str:
    return re.sub(r"\D", "", (text or "").translate(_DEVANAGARI_DIGITS))


def parse_date(text: str, today: date | None = None) -> tuple[str | None, str]:
    text = (text or "").strip().translate(_DEVANAGARI_DIGITS)
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            d = datetime.strptime(text, fmt).date()
            break
        except ValueError:
            continue
    else:
        return None, "invalid_date"
    today = today or date.today()
    age = (today - d).days / 365.25
    if d > today or age > 120:
        return None, "implausible_date"
    return d.strftime("%d/%m/%Y"), ""


def options_for_field(catalog: Catalog, session: Session, field_id: str) -> list[dict]:
    options = catalog.options_for(field_id)
    parent_field = catalog.field(field_id).get("depends_on")
    if parent_field:
        parent = session.values.get(parent_field)
        if parent and parent.ok:
            options = [o for o in options if o.get("parent") == parent.value]
    return options


def normalise(catalog: Catalog, session: Session, field_id: str, raw: str, source: str) -> FieldValue:
    ftype = catalog.field(field_id)["type"]
    raw = (raw or "").strip()
    if not raw:
        return FieldValue("", "", source, False, "empty", raw)
    if ftype == "date":
        value, reason = parse_date(raw)
        return FieldValue(value or raw, value or raw, source, value is not None, reason, raw)
    if ftype == "mobile":
        digits = _digits(raw)
        if digits.startswith("91") and len(digits) == 12:
            digits = digits[2:]
        ok = len(digits) == 10 and digits[0] in "6789"
        return FieldValue(digits, digits, source, ok, "" if ok else "invalid_mobile", raw)
    if ftype == "integer":
        digits = _digits(raw)
        ok = bool(digits) and 0 < int(digits) < 1_000_000_000
        return FieldValue(digits, f"₹{int(digits):,}" if ok else raw, source, ok, "" if ok else "invalid_number", raw)
    if ftype == "id_number":
        digits = _digits(raw)
        return FieldValue(digits, digits, source, len(digits) >= 8, "" if len(digits) >= 8 else "invalid_id", raw)
    if ftype == "select":
        options = options_for_field(catalog, session, field_id)
        by_value = {o["value"]: o for o in options}
        if raw in by_value:  # operator picked from the page's dropdown
            opt = by_value[raw]
            return FieldValue(opt["value"], opt["label"], source, True, "", raw)
        m = match_option(options, raw)
        if m.status == "exact":
            return FieldValue(m.option["value"], m.option["label"], source, True, "", raw)
        if m.status == "suggest":
            return FieldValue(m.option["value"], m.option["label"], source, False, "confirm", raw)
        return FieldValue("", raw, source, False, "not_in_list", raw)
    if ftype == "pincode":
        digits = _digits(raw)
        ok = len(digits) == 6 and digits[0] != "0"
        return FieldValue(digits, digits, source, ok, "" if ok else "invalid_pincode", raw)
    if ftype == "email":
        value = re.sub(r"\s+", "", raw.lower().replace(" at the rate ", "@").replace(" at ", "@").replace(" dot ", "."))
        ok = bool(re.fullmatch(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", value))
        return FieldValue(value, value, source, ok, "" if ok else "invalid_email", raw)
    if ftype == "free_text":  # addresses, courses, institutions: digits allowed
        ok = 0 < len(raw) <= 200
        return FieldValue(raw, raw, source, ok, "" if ok else "invalid_text", raw)
    # plain text (names, village)
    ok = 0 < len(raw) <= 80 and not _digits(raw)
    return FieldValue(raw, raw, source, ok, "" if ok else "invalid_text", raw)


# ---------------------------------------------------------------------------
# Applying ops (ARCH-1)
# ---------------------------------------------------------------------------

def _assign(catalog: Catalog, session: Session, field_id: str, fv: FieldValue) -> None:
    session.values[field_id] = fv
    if fv.reason == "confirm":
        session.pending_confirm = {"field": field_id, "option": fv.value}
    elif session.pending_confirm and session.pending_confirm["field"] == field_id:
        session.pending_confirm = None
    # a changed parent invalidates a dependent dropdown (district -> tehsil)
    for fid, fdef in catalog.fields.items():
        if fdef.get("depends_on") == field_id and fid in session.values:
            child = session.values[fid]
            if child.source == "voice":
                session.values[fid] = normalise(catalog, session, fid, child.raw, "voice")


def apply_ops(catalog: Catalog, session: Session, ops: list[dict]) -> tuple[list[dict], list[dict]]:
    """Apply LLM-proposed ops to the active form. Returns (applied, rejected)."""
    form = catalog.form(session.active_form)
    applied, rejected = [], []
    for op in ops:
        kind, fid, value = op.get("op"), op.get("field"), op.get("value", "")
        if kind == "no_op":
            continue
        if kind not in ("set", "correct") or fid not in form["fields"]:
            rejected.append({**op, "why": "unknown_field_or_op"})
            continue
        if not catalog.field(fid).get("spoken"):
            rejected.append({**op, "why": "not_spoken_field"})  # ID numbers never by voice
            continue
        current = session.values.get(fid)
        if kind == "set" and current and current.source == "operator":
            rejected.append({**op, "why": "operator_value_kept"})
            continue
        fv = normalise(catalog, session, fid, str(value), "voice")
        _assign(catalog, session, fid, fv)
        session.last_field = fid
        applied.append({"field": fid, "kind": "correct" if (kind == "correct" and current) else "set",
                        "old": current.display if current else None, "new": fv.display, "ok": fv.ok})
    return applied, rejected


def manual_set(catalog: Catalog, session: Session, field_id: str, raw: str) -> FieldValue:
    """Operator typed on the page (isTrusted input). Their value wins over voice."""
    if field_id not in catalog.fields:
        raise KeyError(field_id)
    fv = normalise(catalog, session, field_id, raw, "operator")
    if fv.reason == "confirm":  # the operator typed it; take it as their choice
        fv.ok, fv.reason = True, ""
    _assign(catalog, session, field_id, fv)
    return fv


def _classify(text: str) -> str | None:
    said = _norm(text)
    tokens = set(said.split())
    if tokens - YES_WORDS - NO_WORDS - FILLER_WORDS:
        return None   # "रमेश नहीं, रामेश्वर" is a correction, not a no
    if said in NO_WORDS or tokens & NO_WORDS:
        return "no"
    if said in YES_WORDS or tokens & YES_WORDS:
        return "yes"
    return None


def resolve_yes_no(catalog: Catalog, session: Session, transcript: str) -> dict | None:
    """Handle answers to a pending confirmation or the next-form offer."""
    answer = _classify(transcript)
    if answer is None:
        return None
    if session.pending_confirm:
        fid = session.pending_confirm["field"]
        fv = session.values[fid]
        if answer == "yes":
            fv.ok, fv.reason = True, ""
            session.pending_confirm = None
            return {"handled": "confirm_yes", "field": fid}
        session.values[fid] = FieldValue("", fv.raw, "voice", False, "not_in_list", fv.raw)
        session.pending_confirm = None
        return {"handled": "confirm_no", "field": fid}
    if session.awaiting_next_form:
        session.awaiting_next_form = False
        nxt = catalog.form(session.active_form).get("next_form")
        if answer == "yes" and nxt:
            session.active_form = nxt["id"]
            return {"handled": "open_next_form", "form": nxt["id"]}
        session.declined_next_form = True
        return {"handled": "next_form_declined"}
    return None


# ---------------------------------------------------------------------------
# Documents, risks, next question, stats (RISK-1, OV-9, EXP-2)
# ---------------------------------------------------------------------------

def caste_category(catalog: Catalog, session: Session) -> str | None:
    fv = session.values.get("caste")
    if not fv or not fv.ok:
        return None
    for opt in catalog.options_for("caste"):
        if opt["value"] == fv.value:
            return opt.get("category")
    return None


def required_documents(catalog: Catalog, session: Session, form_id: str) -> list[dict]:
    category = caste_category(catalog, session)
    docs = []
    for doc in catalog.form(form_id)["documents"]:
        cond = doc.get("required_when_category")
        if cond is None:
            docs.append({**doc, "chain": None})
        elif category in cond:
            fv = session.values["caste"]
            chain = [c for c in [fv.raw if fv.raw != fv.display else None, fv.display, category, doc["label"]] if c]
            docs.append({**doc, "chain": chain})
    return docs


def compute_risks(catalog: Catalog, session: Session, form_id: str) -> list[dict]:
    """Rejection risks that block Submit on adapters with block_submit (RISK-1, OV-4)."""
    form = catalog.form(form_id)
    risks = []
    caste = session.values.get("caste") if "caste" in form["fields"] else None
    if caste and caste.reason == "not_in_list":
        risks.append({"id": "caste_not_in_list", "field": "caste",
                      "message": f"“{caste.raw}” राजस्थान की जाति सूची में नहीं मिली।"})
    if caste and caste.reason == "confirm":
        risks.append({"id": "caste_unconfirmed", "field": "caste",
                      "message": f"“{caste.raw}” → “{caste.display}”? पुष्टि ज़रूरी है।"})
    for fid in form["fields"]:
        fv = session.values.get(fid)
        if fv and not fv.ok and fv.reason not in ("not_in_list", "confirm", "empty"):
            risks.append({"id": f"invalid:{fid}", "field": fid,
                          "message": f"{catalog.field(fid)['label']}: “{fv.raw}” जाँचें ({fv.reason})"})
    for doc in required_documents(catalog, session, form_id):
        if doc["id"] not in session.docs_ticked:
            risks.append({"id": f"missing_doc:{doc['id']}", "doc": doc["id"], "chain": doc["chain"],
                          "message": f"दस्तावेज़ नहीं दिखाया: {doc['label']}"})
    overridden = session.overrides.get(form_id, {})
    for r in risks:
        session.risks_seen.add(f"{form_id}:{r['id']}")
    return [r for r in risks if r["id"] not in overridden]


def next_question(catalog: Catalog, session: Session) -> dict:
    form_id = session.active_form
    form = catalog.form(form_id)
    if session.pending_confirm:
        fv = session.values[session.pending_confirm["field"]]
        return {"kind": "confirm", "field": session.pending_confirm["field"], "text": f"क्या आपका मतलब “{fv.display}” है?"}
    for fid in form["fields"]:
        fdef = catalog.field(fid)
        if not fdef.get("spoken"):
            continue
        fv = session.values.get(fid)
        if fv is None or (not fv.ok and fv.source == "voice"):
            return {"kind": "field", "field": fid, "text": fdef["question"]}
    nxt = form.get("next_form")
    if nxt and not session.declined_next_form:
        session.awaiting_next_form = True
        return {"kind": "next_form", "field": None, "text": nxt["question"]}
    pending_docs = [d["label"] for d in required_documents(catalog, session, form_id) if d["id"] not in session.docs_ticked]
    if pending_docs:
        return {"kind": "documents", "field": None, "text": "ये दस्तावेज़ दिखाइए: " + ", ".join(pending_docs)}
    return {"kind": "done", "field": None, "text": "सब भर गया। जाँच कर सबमिट करें।"}


def stats(catalog: Catalog, session: Session) -> dict:
    form_id = session.active_form
    spoken = catalog.spoken_fields(form_id)
    by_voice = sum(1 for f in spoken if (fv := session.values.get(f)) and fv.source == "voice" and fv.ok)
    elapsed = int(time.time() - session.started_at) if session.started_at else 0
    return {"risks_caught": len(session.risks_seen), "fields_by_voice": by_voice,
            "spoken_total": len(spoken), "elapsed_s": elapsed}


def state_for(catalog: Catalog, session: Session) -> dict:
    """Everything the extension needs to render the panel and fill the page."""
    form_id = session.active_form
    page = session.page if session.page and session.page["form_id"] == form_id else None
    return {
        "session_id": session.id,
        "consent": session.consent,
        "form": form_id,
        "form_title": catalog.form(form_id)["title"],
        "fields": {fid: {"value": fv.value, "display": fv.display, "source": fv.source, "ok": fv.ok, "reason": fv.reason}
                   for fid, fv in session.values.items() if fid in catalog.form(form_id)["fields"]},
        "documents": [{"id": d["id"], "label": d["label"], "ticked": d["id"] in session.docs_ticked, "chain": d["chain"]}
                      for d in required_documents(catalog, session, form_id)],
        "risks": compute_risks(catalog, session, form_id),
        "overrides": session.overrides.get(form_id, {}),
        "question": next_question(catalog, session),
        "stats": stats(catalog, session),
        "turns": session.turns[-4:],
        "photos": session.photos,
        "page": {"map": page["map"], "signature": page["signature"], "url": page["url"],
                 "page_title": page["form"]["page_title"], "service": page["form"]["service"],
                 "known": len(page["known"]), "total": len(page["form"]["fields"]),
                 "operator_fields": [catalog.field(f)["label"] for f in page["form"]["fields"] if page["map"][f]["manual_only"]],
                 "skipped": page["skipped"]} if page else None,
    }
