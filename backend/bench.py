"""Citizen-mode test bench: python -m backend.bench [--llm]

Runs every phrase in data/bench/citizen_needs.json through the need matcher and prints
the accuracy, the misses, and how many needs that should go to a person did.
--llm also uses Claude for phrases the keyword matcher misses (needs ANTHROPIC_API_KEY).
"""
from __future__ import annotations

import asyncio
import json
import sys
import time

from . import citizen
from .schema import DATA_DIR, load_catalog


async def run(use_llm: bool = False) -> dict:
    cat, g = load_catalog(), citizen.load_guidance()
    cases = json.loads((DATA_DIR / "bench" / "citizen_needs.json").read_text(encoding="utf-8"))["cases"]
    llm = None
    if use_llm:
        from .pipeline import ClaudeExtractor
        llm = ClaudeExtractor()
    titles = {k: cat.services[k]["title"] for k in g["services"] if k in cat.services}
    misses, right, ms = [], 0, []
    for c in cases:
        t0 = time.monotonic()
        got = citizen.match_need(cat, g, c["said"])
        if not got and llm:
            got = await llm.need(c["said"], titles)
        ms.append((time.monotonic() - t0) * 1000)
        if got == c["expect"]:
            right += 1
        else:
            misses.append({"said": c["said"], "expect": c["expect"], "got": got})
    handoff = [c for c in cases if c["expect"] is None]
    wrong_service = [m for m in misses if m["got"] is not None]   # the costly kind: confident and wrong
    return {"cases": len(cases), "right": right, "accuracy": round(right / len(cases), 3),
            "handed_off_correctly": sum(1 for c in handoff if not any(m["said"] == c["said"] for m in misses)),
            "should_hand_off": len(handoff), "wrong_service": len(wrong_service),
            "median_ms": round(sorted(ms)[len(ms) // 2], 1), "misses": misses}


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run("--llm" in sys.argv)), ensure_ascii=False, indent=2))
