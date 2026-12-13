"""Page mode: turn the fields FormBol's extension read off any application page into a
form the rest of FormBol can ask about and fill.

The extension sends what it saw: each control's label, type, options and whether it is
required. This module
  - drops anything that is a sign-in, password, OTP or CAPTCHA control (also refused in the extension),
  - matches fields it already knows (name, father's name, date of birth, caste...) so their
    Hindi questions, validators and document rules carry over,
  - keeps ID and bank numbers for the operator to type (never asked by voice),
  - uses the page's own dropdown options, so values fit the real page,
  - writes a Hindi question for every other field,
  - picks a document checklist when the page title matches a known service.
Nothing here calls the network; Hindi questions for English labels can be improved by
the LLM afterwards (see pipeline.ClaudeExtractor.questions).
"""
from __future__ import annotations

import hashlib
import re

from . import rules
from .schema import Catalog

PAGE_FORM_ID = "page"
MAX_FIELDS = 60

_SKIP = re.compile(r"password|passwd|otp|captcha|one.?time|login|log in|user ?name|user ?id|sign.?in|"
                   r"पासवर्ड|ओटीपी|कैप्चा|लॉगिन|सुरक्षा कोड|security code|verification code", re.I)
_SENSITIVE = re.compile(r"aadha?ar|आधार|\bpan\b|पैन|account|खाता|ifsc|\bbank\b|बैंक|voter|मतदाता|epic|passport|"
                        r"पासपोर्ट|ration card (?:no|num)|राशन कार्ड (?:संख्या|नंबर)|\buid\b|\bcard no", re.I)
_RELATION = [("father_name", re.compile(r"father|पिता|husband|पति|guardian|संरक्षक", re.I)),
             ("mother_name", re.compile(r"mother|माता|माँ|मां", re.I))]
_NAME = re.compile(r"name|नाम", re.I)
_GENERIC = {"नंबर", "नाम", "काम", "number", "name", "no", "स्रोत", "source"}
_PLACEHOLDER_OPTION = re.compile(r"^\s*(-+.*-+|select.*|choose.*|चुनें.*|चुनिए.*|--)\s*$", re.I)
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")


def _norm(text: str) -> str:
    text = re.sub(r"[^\w\sऀ-ॿ/']", " ", (text or "").lower()).replace("’", "'")
    return re.sub(r"\s+", " ", text).strip()


def _has_phrase(label: str, phrase: str) -> bool:
    return f" {_norm(phrase)} " in f" {label} "


def clean_label(raw: str) -> str:
    text = re.sub(r"[*:：]+", " ", raw or "")
    return re.sub(r"\s+", " ", text).strip()[:80]


def match_known_field(catalog: Catalog, label: str, ftype: str) -> str | None:
    """The shared field this label asks for, or None. Whole words only ("आयु" is not "आय")."""
    lab = _norm(label)
    if not lab:
        return None
    for fid, pattern in _RELATION:
        if pattern.search(lab) and _NAME.search(lab):
            return fid
    if lab in ("name", "नाम", "पूरा नाम", "full name"):
        return "applicant_name"
    best, best_len = None, 0
    for fid, fdef in catalog.fields.items():
        if fid in ("father_name", "mother_name"):
            continue  # only through the relation check above
        for kw in [fdef["label"], *fdef.get("keywords", [])]:
            k = _norm(kw)
            if k in _GENERIC or len(k) < 2:
                continue
            if _has_phrase(lab, k) and len(k) > best_len:
                best, best_len = fid, len(k)
    if best and ftype == "select" and catalog.field(best)["type"] not in ("select",):
        return None  # a dropdown can't hold a typed value like a name
    return best


def guess_type(label: str, page_type: str) -> str:
    lab = _norm(label)
    if page_type in ("select", "radio"):
        return "select"
    if page_type == "date" or re.search(r"तिथि|तारीख|date|dob|d o b", lab):
        return "date"
    if page_type == "email" or re.search(r"e ?mail|ईमेल", lab):
        return "email"
    if page_type == "tel" or re.search(r"mobile|मोबाइल|phone|फोन|फ़ोन|contact", lab):
        return "mobile"
    if re.search(r"pin ?code|पिन ?कोड|पिनकोड|postal code", lab):
        return "pincode"
    if page_type == "number" or re.search(r"आयु|उम्र|\bage\b|income|आय|amount|राशि|वेतन|salary|fee|फीस|marks|अंक", lab):
        return "integer"
    if page_type == "textarea" or re.search(r"address|पता", lab):
        return "free_text"
    return "text" if _NAME.search(lab) else "free_text"


def _page_options(page_opts: list[dict], catalog_opts: list[dict]) -> list[dict]:
    """The page's own options (so filled values fit the page), with the shared list's
    spoken variants and caste categories copied over where the labels agree."""
    out = []
    for o in page_opts or []:
        value, label = str(o.get("value", "")), clean_label(o.get("label", ""))
        if value == "" or not label and value in ("0", "-1") or _PLACEHOLDER_OPTION.match(label):
            continue  # "-- चुनें --" style placeholders
        parts = [p.strip() for p in re.split(r"\s+/\s+", label) if p.strip()]   # "जोधपुर / Jodhpur", "Widow / Widower"
        entry = {"value": value, "label": label or value, "variants": [label, *parts] if len(parts) > 1 else [label] if label else []}
        if catalog_opts:
            m = next((m for m in (rules.match_option(catalog_opts, t) for t in [label, *parts]) if m.status == "exact"), None)
            if m:
                entry["variants"] = list(dict.fromkeys([*entry["variants"], *m.option.get("variants", []), m.option["label"]]))
                for k in ("category",):
                    if k in m.option:
                        entry[k] = m.option[k]
        out.append(entry)
    return out


def question_for(label: str, ftype: str, options: list[dict]) -> str:
    """Hindi question from the page's own label (the LLM may replace English ones later)."""
    if ftype == "select" and 1 < len(options) <= 4:
        return f"{label}: " + ", ".join(o["label"] for o in options[:-1]) + f" या {options[-1]['label']}?"
    if _DEVANAGARI.search(label):
        return f"{label} बताइए।"
    return f"“{label}” बताइए।"


def match_service(catalog: Catalog, title: str) -> tuple[str | None, dict | None]:
    text = _norm(title)
    best, best_len = None, 0
    for sid, svc in catalog.services.items():
        for kw in svc.get("match", []):
            k = _norm(kw)
            if k and k in text and len(k) > best_len:
                best, best_len = sid, len(k)
    return (best, catalog.services[best]) if best else (None, None)


def _page_id(label: str, page_type: str, used: set) -> str:
    """An id for a field FormBol has no name for, the same each time the page is read, so a
    re-read (next step of a form, a section that opened) keeps the answers already given."""
    base = "pg_" + hashlib.sha1(f"{_norm(label)}|{page_type}".encode()).hexdigest()[:8]
    fid, n = base, 2
    while fid in used:   # the same label twice on one page (two "Name" boxes)
        fid, n = f"{base}_{n}", n + 1
    return fid


def build_page_form(catalog: Catalog, scan: dict) -> dict:
    """scan = {"title", "url", "fields": [{"selector", "label", "type", "options", "required", "frame"}]}

    type is the control as the page shows it: text, date, number, select, radio, textarea, also
    "combo" (a custom dropdown or type-ahead box; its options when the page lists them) and
    "editable" (a contenteditable box). frame is the address of the frame the field is in."""
    title = clean_label(scan.get("title", "")) or "ऑनलाइन फॉर्म"
    service_id, service = match_service(catalog, " ".join([scan.get("title", ""), scan.get("heading", "")]))
    fields, option_lists, page_map, order, required, skipped = {}, {}, {}, [], [], []
    values = {}   # what is already on the page, for spoken fields only (never ID or bank numbers)
    used = set()
    for i, f in enumerate((scan.get("fields") or [])[:MAX_FIELDS]):
        label = clean_label(f.get("label") or f.get("name") or "")
        page_type = f.get("type", "text")
        if not f.get("selector") or page_type in ("password", "hidden", "file", "checkbox", "submit", "button"):
            continue
        if _SKIP.search(label) or _SKIP.search(f.get("name") or ""):
            skipped.append(label or f.get("name", ""))
            continue
        # a custom dropdown that listed its options is a dropdown; one that didn't is typed into
        listed = page_type == "combo" and bool(_page_options(f.get("options"), []))
        as_type = "select" if listed else {"combo": "text", "editable": "textarea"}.get(page_type, page_type)
        sensitive = bool(_SENSITIVE.search(label))
        ftype = guess_type(label, as_type)
        known = None if sensitive else match_known_field(catalog, label, ftype)
        if known and known in used:
            known = None  # a second "name" on the page is its own field
        fid = known or _page_id(label or f.get("name", ""), as_type, used)
        used.add(fid)
        if known:
            fdef = {k: v for k, v in catalog.field(known).items() if k != "depends_on"}
            fdef["label"] = label or fdef["label"]
        else:
            fdef = {"type": "id_number" if sensitive else ftype, "label": label or f"फ़ील्ड {i + 1}",
                    "keywords": [w for w in _norm(label).split() if len(w) > 2 and w not in _GENERIC],
                    "question": None, "spoken": not sensitive}
        if page_type == "combo" and not listed and fdef["type"] == "select":
            # a known dropdown field (district...) shown as a type-ahead box with no list to read:
            # fill the spoken word; the page's own list picks the match
            fdef["type"] = "text"
            fdef.pop("options", None)
        elif fdef["type"] == "select" or as_type in ("select", "radio"):
            key = f"page:{fid}"
            base_opts = catalog.options_for(known) if known and catalog.field(known).get("options") else []
            option_lists[key] = _page_options(f.get("options"), base_opts)
            fdef["type"], fdef["options"] = "select", key
        if fdef.get("spoken") and not fdef.get("question"):
            fdef["question"] = question_for(fdef["label"], fdef["type"], option_lists.get(fdef.get("options"), []))
        fields[fid] = fdef
        order.append(fid)
        page_map[fid] = {"selector": f["selector"], "type": page_type if page_type in ("radio", "select", "combo", "editable")
                         else "text", "input_type": page_type, "frame": f.get("frame") or "",
                         "manual_only": not fdef.get("spoken")}
        if f.get("required"):
            required.append(fid)
        on_page = str(f.get("value") or "").strip()[:200]
        if on_page and fdef.get("spoken"):
            if fdef["type"] != "select" or on_page in {o["value"] for o in option_lists[fdef["options"]]}:
                values[fid] = on_page
    documents = []
    if service:
        documents = service.get("documents") or catalog.form(service.get("documents_from_form", service_id))["documents"]
    form = {"title": (service or {}).get("title") or title, "page_title": title, "fields": order, "required": required,
            "documents": documents, "next_form": None, "service": service_id}
    sig = hashlib.sha1("|".join(f"{k}:{v['frame']}:{v['selector']}" for k, v in page_map.items()).encode()).hexdigest()[:10]
    return {"form_id": PAGE_FORM_ID, "form": form, "fields": fields, "option_lists": option_lists, "map": page_map,
            "url": scan.get("url", ""), "signature": sig, "skipped": skipped, "values": values,
            "known": [f for f in order if not f.startswith("pg_")]}


def catalog_for(base: Catalog, session: rules.Session) -> Catalog:
    """The catalog this session's active form is read against."""
    page = session.page
    if page and session.active_form == page["form_id"]:
        return base.extended(page["fields"], {page["form_id"]: page["form"]}, page["option_lists"])
    return base


def apply_page(base: Catalog, session: rules.Session, page: dict) -> None:
    """Make the read page the active form. Answers already given carry over and are
    re-checked against this page's own dropdown lists."""
    session.page = page
    session.active_form = page["form_id"]
    session.awaiting_next_form = False
    session.pending_confirm = None
    cat = catalog_for(base, session)
    for fid in page["form"]["fields"]:
        fv = session.values.get(fid)
        if fv:
            recheck(cat, session, fid)
    # values already on the page (typed before the page was read, or pre-filled by the portal)
    # count as the operator's: FormBol doesn't ask for them again and only an explicit correction replaces them
    for fid, raw in page.pop("values", {}).items():
        if fid not in session.values:
            rules.manual_set(cat, session, fid, raw)


def recheck(cat: Catalog, session: rules.Session, fid: str) -> None:
    fv = session.values.get(fid)
    if not fv:
        return
    raw = fv.raw or fv.display
    if fv.source == "operator":
        rules.manual_set(cat, session, fid, raw)
    else:
        rules._assign(cat, session, fid, rules.normalise(cat, session, fid, raw, "voice"))


def update_options(base: Catalog, session: rules.Session, fid: str, options: list[dict]) -> None:
    """A dependent dropdown (tehsil after district) loaded new options on the page."""
    page = session.page
    if not page or fid not in page["fields"] or not page["fields"][fid].get("options"):
        raise KeyError(fid)
    key = page["fields"][fid]["options"]
    known_base = base.options_for(fid) if fid in base.fields and base.field(fid).get("options") else []
    page["option_lists"][key] = _page_options(options, known_base)
    if session.active_form == page["form_id"]:
        recheck(catalog_for(base, session), session, fid)
