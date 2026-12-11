"""Licence keys for e-Mitra shops on a hosted FormBol server.

Off unless FORMBOL_LICENCES points to a JSON file. Only key hashes are stored:
  {"keys": {"<sha256 of key>": {"shop": "...", "until": "YYYY-MM-DD", "devices": 2}}}
Issue a key:   python -m backend.licence new "Shop name" --until 2027-01-31 --devices 2
Renew a shop:  python -m backend.licence renew "Shop name" --until 2027-02-28
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import secrets
from pathlib import Path

EXPIRED = "इस दुकान का FormBol प्लान ख़त्म हो गया है। चालू करवाने के लिए FormBol टीम से बात करें।"
INVALID = "FormBol लाइसेंस कुंजी सही नहीं है। साइड पैनल की ⚙ सेटिंग में कुंजी देखें।"
TOO_MANY = "इस कुंजी पर तय गिनती से ज़्यादा कंप्यूटर चल रहे हैं। FormBol टीम से बात करें।"


def _hash(key: str) -> str:
    return hashlib.sha256(key.strip().encode()).hexdigest()


class Licences:
    def __init__(self, path: Path):
        self.path = path
        self.seen: dict[str, set[str]] = {}   # key hash -> device ids seen since the server started

    def _keys(self) -> dict:
        # re-read every check, so a renewal or a new shop works without a restart
        return json.loads(self.path.read_text(encoding="utf-8")).get("keys", {})

    def check(self, key: str | None, device: str | None, today: dt.date | None = None) -> str | None:
        """None if the request may go ahead, otherwise the Hindi reason to show the operator."""
        if not key:
            return INVALID
        h = _hash(key)
        entry = self._keys().get(h)
        if not entry:
            return INVALID
        if (today or dt.date.today()) > dt.date.fromisoformat(entry["until"]):
            return EXPIRED
        devices = self.seen.setdefault(h, set())
        if device and device not in devices:
            if len(devices) >= int(entry.get("devices", 1)):
                return TOO_MANY
            devices.add(device)
        return None


def _main() -> None:
    ap = argparse.ArgumentParser(prog="python -m backend.licence")
    ap.add_argument("action", choices=["new", "renew"])
    ap.add_argument("shop")
    ap.add_argument("--until", required=True, help="last day the plan is active, YYYY-MM-DD")
    ap.add_argument("--devices", type=int, default=1)
    ap.add_argument("--file", default="licences.json")
    a = ap.parse_args()
    dt.date.fromisoformat(a.until)
    path = Path(a.file)
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"keys": {}}
    if a.action == "new":
        key = "fb-" + secrets.token_urlsafe(18)
        data["keys"][_hash(key)] = {"shop": a.shop, "until": a.until, "devices": a.devices}
        print(f"Key for {a.shop} (shown once, give it to the shop): {key}")
    else:
        hits = [v for v in data["keys"].values() if v["shop"] == a.shop]
        if not hits:
            raise SystemExit(f"No shop named {a.shop!r} in {path}")
        for v in hits:
            v["until"] = a.until
        print(f"{a.shop} active until {a.until}")
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    _main()
