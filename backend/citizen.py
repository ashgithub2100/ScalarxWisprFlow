"""Citizen mode: a citizen says what they need in their own words; FormBol answers aloud
with the service, the counter steps and the documents to bring.

FormBol only says what data/guidance.json and data/forms.json hold for that service.
Questions those files can't answer (amounts, eligibility, status, dates) get a plain
"I don't know for sure, ask the operator" and are marked for a person to take over.
"""
from __future__ import annotations

import json
import re

from .schema import DATA_DIR, Catalog
from .scan import _norm

# questions whose answers aren't in the guidance file: never guessed
_UNSURE = re.compile(r"कितन[ाेी]|कब तक|कब मिल|पात्र|योग्य|मिलेगा क्या|मिलेगी क्या|स्टेटस|status|"
                     r"how much|eligib|when will|रिजेक्ट|reject|क्यों नहीं", re.I)


def load_guidance(path=DATA_DIR / "guidance.json") -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def match_need(catalog: Catalog, guidance: dict, text: str) -> str | None:
    """Longest spoken phrase wins, so "आय प्रमाण" beats a bare "पेंशन"."""
    said = _norm(text)
    best, best_len = None, 0
    for sid, g in guidance["services"].items():
        if sid not in catalog.services:
            continue
        for phrase in g["need"]:
            p = _norm(phrase)
            if p and p in said and len(p) > best_len:
                best, best_len = sid, len(p)
    return best


def answer(catalog: Catalog, guidance: dict, text: str, service_id: str | None) -> dict:
    """service_id: what match_need (or the LLM) picked, or None."""
    always = guidance["always"]
    if not service_id:
        return {"service": None, "say": always["unknown_need"], "steps": [], "documents": [],
                "source": None, "escalate": True}
    svc, g = catalog.services[service_id], guidance["services"][service_id]
    docs = [d["label"] for d in svc["documents"]]
    parts = [f"{svc['title']} के लिए:", *g["steps"], "ये दस्तावेज़ साथ लाइए: " + ", ".join(docs) + "।"]
    src = g.get("source")
    parts.append(f"यह जानकारी {src['title']} से है।" if src else always["no_source"])
    unsure = bool(_UNSURE.search(text))
    if unsure:
        parts.insert(0, always["unsure"])
    return {"service": service_id, "title": svc["title"], "say": " ".join(parts), "steps": g["steps"],
            "documents": docs, "source": src, "escalate": unsure}
