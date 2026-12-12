"""Licence keys for e-Mitra shops on a hosted FormBol server.

Off unless FORMBOL_LICENCES points to a JSON file. Only key hashes are stored:
  {"keys": {"<sha256 of key>": {"shop": "...", "until": "YYYY-MM-DD", "devices": 2, "hint": "…x7Qa", "paused": false,
                                "seats": {"<sha256 of computer id>": {"bound": "...", "cur": "<sha256 of token>", ...}}}}}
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
import threading
import time
from pathlib import Path

EXPIRED = "इस दुकान का FormBol प्लान ख़त्म हो गया है। चालू करवाने के लिए FormBol टीम से बात करें।"
INVALID = "FormBol लाइसेंस कुंजी सही नहीं है। साइड पैनल की ⚙ सेटिंग में कुंजी देखें।"
TOO_MANY = "इस कुंजी पर तय गिनती से ज़्यादा कंप्यूटर चल रहे हैं। FormBol टीम से बात करें।"
PAUSED = "इस दुकान का FormBol प्लान रोका गया है। FormBol टीम से बात करें।"
NO_DEVICE = "इस कंप्यूटर की पहचान नहीं मिली। FormBol एक्सटेंशन को नया करें या फिर से लोड करें।"
LOCKED = "इस FormBol सर्वर पर लाइसेंस जाँच चालू नहीं है, इसलिए यह दूसरे कंप्यूटरों के लिए बंद है। FormBol टीम से बात करें।"
COPIED = "इस कंप्यूटर की पहचान किसी दूसरे कंप्यूटर पर भी चल रही है, इसलिए इसे रोका गया है। FormBol टीम से बात करें।"
MAX_DEVICE_ID = 100  # the extension sends a UUID; anything much longer is not ours
# Seat tokens: each bound computer holds a secret the server changes every few minutes. A computer id
# copied onto a second PC carries an old token as soon as both are used, and the seat is stopped.
ROTATE_S = 5 * 60     # how often a computer's token changes (one file write per change)
RACE_S = 15           # two calls from one computer in flight while its token changes: both may pass
FIRST_S = 10 * 60     # a new computer whose first answer was lost may ask again without a token this long
ONLINE_S = 10 * 60   # a computer counts as connected if it made a call in the last 10 minutes


def key_hash(key: str) -> str:
    return hashlib.sha256(key.strip().encode()).hexdigest()


def _new_key() -> str:
    return "fb-" + secrets.token_urlsafe(18)


class Licences:
    def __init__(self, path: Path):
        self.path = path
        self.last: dict[str, dict[str, float]] = {}   # key hash -> device hash -> last call (unix time)
        self.lock = threading.Lock()   # seats are read, changed and saved in one step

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
                         "devices_seen": len(e.get("seats", {})),
                         "copied": sum(1 for x in e.get("seats", {}).values() if x.get("copied")),
                         "online": sum(1 for t in last.values() if now - t <= ONLINE_S),
                         "last_active": max(last.values(), default=None),
                         "hint": e.get("hint", ""), "created": e.get("created", "")})
        return sorted(rows, key=lambda r: r["shop"].lower())

    def create(self, shop: str, until: str, devices: int = 1) -> tuple[str, str]:
        """Returns (shop id, key). The key is shown once; only its hash is kept."""
        with self.lock:
            return self._create(shop, until, devices)

    def _create(self, shop: str, until: str, devices: int) -> tuple[str, str]:
        dt.date.fromisoformat(until)
        data, key = self._data(), _new_key()
        h = key_hash(key)
        data["keys"][h] = {"shop": shop.strip(), "until": until, "devices": max(1, int(devices)),
                           "hint": "…" + key[-4:], "created": dt.date.today().isoformat()}
        self._save(data)
        return h[:12], key

    def update(self, shop_id: str, **changes) -> None:
        with self.lock:
            self._update(shop_id, **changes)

    def _update(self, shop_id: str, **changes) -> None:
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
        """New key for a shop (old one stops working at once, its computers are freed). Returns (new shop id, key)."""
        with self.lock:
            data, key = self._data(), _new_key()
            old = self._find(data, shop_id)
            entry = {**data["keys"].pop(old), "hint": "…" + key[-4:]}
            entry.pop("seats", None)
            h = key_hash(key)
            data["keys"][h] = entry
            self._save(data)
        self.last.pop(old, None)
        return h[:12], key

    def reset_devices(self, shop_id: str) -> None:
        """Free all of a shop's computers (also ones stopped for a copied id); each binds again on its next call."""
        with self.lock:
            data = self._data()
            h = self._find(data, shop_id)
            data["keys"][h].pop("seats", None)
            self._save(data)
        self.last.pop(h, None)

    def admit(self, key: str | None, device: str | None, seat: str | None = None,
              today: dt.date | None = None, now: float | None = None) -> tuple[str | None, str | None]:
        """(None, token) if the request may go ahead, else (the Hindi reason for the operator, None).

        Computers bound to a key are kept in the licence file, so a restart does not free them. A
        returned token is new and must come back as `seat` on the next call; None means keep the old one."""
        if not key:
            return INVALID, None
        h = key_hash(key)
        device = (device or "").strip()
        now = now or time.time()
        with self.lock:
            data = self._data()
            reason = self._plan_reason(data["keys"].get(h), today)
            if reason:
                return reason, None
            # Every computer must say who it is, or the computer limit would not count it.
            if not device or len(device) > MAX_DEVICE_ID:
                return NO_DEVICE, None
            entry, d = data["keys"][h], key_hash(device)
            seats = entry.setdefault("seats", {})
            st, token = seats.get(d), None
            if st is None:
                if len(seats) >= int(entry.get("devices", 1)):
                    return TOO_MANY, None
                token = _new_key()
                seats[d] = st = {"bound": dt.date.fromtimestamp(now).isoformat(), "bound_at": now,
                                 "cur": key_hash(token), "prev": None, "changed": now, "used": False}
            elif st.get("copied"):
                return COPIED, None
            elif not st.get("cur"):          # bound before seat tokens existed: hand this computer one
                token = _new_key()
                st.update(cur=key_hash(token), prev=None, changed=now, used=False, bound_at=now)
            else:
                given = key_hash(seat) if seat else None
                if given and given == st["cur"]:
                    if now - st["changed"] >= ROTATE_S:      # time for a new token
                        token = _new_key()
                        st.update(prev=st["cur"], cur=key_hash(token), changed=now, used=False)
                    elif not st["used"]:
                        st["used"] = True                   # this computer has the newest token
                    else:
                        self._touch(h, d, now)
                        return None, None                   # nothing changed, nothing to save
                elif given and given == st.get("prev") and now - st["changed"] <= RACE_S:
                    self._touch(h, d, now)                  # two calls from this computer crossed while
                    return None, None                       # the token changed; the other one brings it
                elif (not given and st.get("prev") is None and not st["used"]
                      and now - st.get("bound_at", 0) <= FIRST_S):
                    token = _new_key()   # the answer to this computer's very first call was lost
                    st.update(cur=key_hash(token), changed=now)
                elif given and given == st.get("prev") and not st["used"]:
                    token = _new_key()   # the new token's answer was lost; a fresh one, so a copy holding
                    st.update(cur=key_hash(token), changed=now)   # the lost one would go stale
                else:
                    st["copied"] = True      # no token, or one from an older turn: two computers share this id
                    self._save(data)
                    return COPIED, None
            self._save(data)
        self._touch(h, d, now)
        return None, token

    def _touch(self, h: str, d: str, now: float) -> None:
        self.last.setdefault(h, {})[d] = now

    def plan_reason(self, h: str | None, today: dt.date | None = None) -> str | None:
        """Is the plan behind this key hash still usable (exists, not paused, not past its last day)?"""
        return self._plan_reason(self._keys().get(h) if h else None, today)

    @staticmethod
    def _plan_reason(entry: dict | None, today: dt.date | None = None) -> str | None:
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
