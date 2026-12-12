"""Licence keys for e-Mitra shops on a hosted FormBol server.

Off unless FORMBOL_LICENCES points to a JSON file. Only key hashes are stored:
  {"keys": {"<sha256 of key>": {"shop": "...", "until": "YYYY-MM-DD", "devices": 2, "hint": "…x7Qa", "paused": false}}}
Shops are also managed from the admin console (/admin) when FORMBOL_ADMIN_TOKEN is set.
Issue a key:   python -m backend.licence new "Shop name" --until 2027-01-31 --devices 2
Renew a shop:  python -m backend.licence renew "Shop name" --until 2027-02-28
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import secrets
import time
from pathlib import Path

EXPIRED = "इस दुकान का FormBol प्लान ख़त्म हो गया है। चालू करवाने के लिए FormBol टीम से बात करें।"
INVALID = "FormBol लाइसेंस कुंजी सही नहीं है। साइड पैनल की ⚙ सेटिंग में कुंजी देखें।"
TOO_MANY = "इस कुंजी पर तय गिनती से ज़्यादा कंप्यूटर चल रहे हैं। FormBol टीम से बात करें।"
PAUSED = "इस दुकान का FormBol प्लान रोका गया है। FormBol टीम से बात करें।"
NO_DEVICE = "इस कंप्यूटर की पहचान नहीं मिली। FormBol एक्सटेंशन को नया करें या फिर से लोड करें।"
LOCKED = "इस FormBol सर्वर पर लाइसेंस जाँच चालू नहीं है, इसलिए यह दूसरे कंप्यूटरों के लिए बंद है। FormBol टीम से बात करें।"
MAX_DEVICE_ID = 100  # the extension sends a UUID; anything much longer is not ours
ONLINE_S = 10 * 60   # a computer counts as connected if it made a call in the last 10 minutes


def key_hash(key: str) -> str:
    return hashlib.sha256(key.strip().encode()).hexdigest()


def _new_key() -> str:
    return "fb-" + secrets.token_urlsafe(18)


class Licences:
    def __init__(self, path: Path):
        self.path = path
        self.seen: dict[str, set[str]] = {}   # key hash -> device ids seen since the server started
        self.last: dict[str, dict[str, float]] = {}   # key hash -> device id -> last call (unix time)

    def _data(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {"keys": {}}

    def _keys(self) -> dict:
        # re-read every check, so a renewal or a new shop works without a restart
        return self._data().get("keys", {})

    def _save(self, data: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    # --- admin console ------------------------------------------------------
    # A shop is addressed by the first 12 characters of its key hash, never by the key.

    def _find(self, data: dict, shop_id: str) -> str:
        hits = [h for h in data["keys"] if h[:12] == shop_id]
        if len(hits) != 1:
            raise KeyError(shop_id)
        return hits[0]

    def shops(self, today: dt.date | None = None, now: float | None = None) -> list[dict]:
        today, now = today or dt.date.today(), now or time.time()
        rows = []
        for h, e in self._keys().items():
            until = dt.date.fromisoformat(e["until"])
            days_left = (until - today).days
            last = self.last.get(h, {})
            status = ("paused" if e.get("paused") else "expired" if days_left < 0
                      else "expiring" if days_left <= 7 else "active")
            rows.append({"id": h[:12], "shop": e["shop"], "until": e["until"], "days_left": days_left,
                         "status": status, "device_limit": int(e.get("devices", 1)),
                         "devices_seen": len(self.seen.get(h, ())),
                         "online": sum(1 for t in last.values() if now - t <= ONLINE_S),
                         "last_active": max(last.values(), default=None),
                         "hint": e.get("hint", ""), "created": e.get("created", "")})
        return sorted(rows, key=lambda r: r["shop"].lower())

    def create(self, shop: str, until: str, devices: int = 1) -> tuple[str, str]:
        """Returns (shop id, key). The key is shown once; only its hash is kept."""
        dt.date.fromisoformat(until)
        data, key = self._data(), _new_key()
        h = key_hash(key)
        data["keys"][h] = {"shop": shop.strip(), "until": until, "devices": max(1, int(devices)),
                           "hint": "…" + key[-4:], "created": dt.date.today().isoformat()}
        self._save(data)
        return h[:12], key

    def update(self, shop_id: str, **changes) -> None:
        data = self._data()
        e = data["keys"][self._find(data, shop_id)]
        if changes.get("shop"):
            e["shop"] = changes["shop"].strip()
        if changes.get("until"):
            dt.date.fromisoformat(changes["until"])
            e["until"] = changes["until"]
        if changes.get("devices") is not None:
            e["devices"] = max(1, int(changes["devices"]))
        if changes.get("paused") is not None:
            e["paused"] = bool(changes["paused"])
        self._save(data)

    def rotate(self, shop_id: str) -> tuple[str, str]:
        """New key for a shop (old one stops working at once). Returns (new shop id, key)."""
        data, key = self._data(), _new_key()
        old = self._find(data, shop_id)
        entry = {**data["keys"].pop(old), "hint": "…" + key[-4:]}
        h = key_hash(key)
        data["keys"][h] = entry
        self._save(data)
        self.seen.pop(old, None)
        self.last.pop(old, None)
        return h[:12], key

    def reset_devices(self, shop_id: str) -> None:
        h = self._find(self._data(), shop_id)
        self.seen.pop(h, None)
        self.last.pop(h, None)

    def check(self, key: str | None, device: str | None, today: dt.date | None = None) -> str | None:
        """None if the request may go ahead, otherwise the Hindi reason to show the operator."""
        if not key:
            return INVALID
        h = key_hash(key)
        reason = self.plan_reason(h, today)
        if reason:
            return reason
        # Every computer must say who it is, or the computer limit would not count it.
        device = (device or "").strip()
        if not device or len(device) > MAX_DEVICE_ID:
            return NO_DEVICE
        devices = self.seen.setdefault(h, set())
        if device not in devices:
            if len(devices) >= int(self._keys()[h].get("devices", 1)):
                return TOO_MANY
            devices.add(device)
        self.last.setdefault(h, {})[device] = time.time()
        return None

    def plan_reason(self, h: str | None, today: dt.date | None = None) -> str | None:
        """Is the plan behind this key hash still usable (exists, not paused, not past its last day)?"""
        entry = self._keys().get(h) if h else None
        if not entry:
            return INVALID
        if entry.get("paused"):
            return PAUSED
        if (today or dt.date.today()) > dt.date.fromisoformat(entry["until"]):
            return EXPIRED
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
    if a.action == "new":
        _, key = Licences(path).create(a.shop, a.until, a.devices)
        print(f"Key for {a.shop} (shown once, give it to the shop): {key}")
        return
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"keys": {}}
    hits = [v for v in data["keys"].values() if v["shop"] == a.shop]
    if not hits:
        raise SystemExit(f"No shop named {a.shop!r} in {path}")
    for v in hits:
        v["until"] = a.until
    print(f"{a.shop} active until {a.until}")
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    _main()
