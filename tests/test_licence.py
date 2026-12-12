import datetime as dt
import importlib
import json

from fastapi.testclient import TestClient

from backend import licence


def _store(tmp_path, until="2027-01-31", devices=1):
    p = tmp_path / "licences.json"
    p.write_text(json.dumps({"keys": {licence.key_hash("fb-good"): {"shop": "Ram e-Mitra", "until": until, "devices": devices}}}))
    return p


def test_check_key_expiry_and_device_limit(tmp_path):
    lic = licence.Licences(_store(tmp_path))
    day = dt.date(2027, 1, 15)
    assert lic.admit(None, "pc1", today=day)[0] == licence.INVALID
    assert lic.admit("fb-wrong", "pc1", today=day)[0] == licence.INVALID
    reason, seat = lic.admit("fb-good", "pc1", today=day)
    assert reason is None and seat
    assert lic.admit("fb-good", "pc1", seat, today=day) == (None, None)   # same computer again
    assert lic.admit("fb-good", "pc2", today=day)[0] == licence.TOO_MANY
    assert lic.admit("fb-good", "pc1", seat, today=dt.date(2027, 2, 1))[0] == licence.EXPIRED


def test_renewal_works_without_restart(tmp_path):
    p = _store(tmp_path, until="2026-01-01")
    lic = licence.Licences(p)
    assert lic.admit("fb-good", "pc1")[0] == licence.EXPIRED
    _store(tmp_path, until="2999-01-01")
    assert lic.admit("fb-good", "pc1")[0] is None


def _client(monkeypatch, path=None):
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.setenv("FORMBOL_EXTRACTOR", "rules")
    if path:
        monkeypatch.setenv("FORMBOL_LICENCES", str(path))
    else:
        monkeypatch.delenv("FORMBOL_LICENCES", raising=False)
    import backend.app as appmod
    importlib.reload(appmod)
    return TestClient(appmod.app)


def test_server_asks_for_a_key_only_when_licences_are_on(tmp_path, monkeypatch):
    open_c = _client(monkeypatch)
    assert open_c.post("/session").status_code == 200 and open_c.get("/health").json()["licence"] is False

    c = _client(monkeypatch, _store(tmp_path, until="2999-01-01", devices=2))
    r = c.post("/session")
    assert r.status_code == 402 and r.json()["detail"] == licence.INVALID
    assert c.post("/citizen/ask", data={"text": "पेंशन"}).status_code == 402
    ok = {"X-FormBol-Key": "fb-good", "X-FormBol-Device": "pc1"}
    assert c.post("/session", headers=ok).status_code == 200
    assert c.post("/citizen/ask", data={"text": "पेंशन"}, headers=ok).status_code == 200
    # free pages stay open: health, the demo, the slip
    assert c.get("/health").status_code == 200 and c.get("/health").json()["licence"] is True
    assert c.get("/citizen/slip", params={"service": "scholarship"}).status_code == 200


def test_admin_console_manages_shops(tmp_path, monkeypatch):
    monkeypatch.setenv("FORMBOL_ADMIN_TOKEN", "s3cret")
    c = _client(monkeypatch, _store(tmp_path, until="2999-01-01", devices=1))
    assert c.get("/admin/api/shops").status_code == 401
    admin = {"Authorization": "Bearer s3cret"}
    assert c.get("/admin/api/shops", headers={"Authorization": "Bearer nope"}).status_code == 401

    made = c.post("/admin/api/shops", json={"shop": "Shyam e-Mitra", "until": "2999-02-01", "devices": 2}, headers=admin).json()
    key, sid = made["key"], made["id"]
    assert key.startswith("fb-") and key not in (tmp_path / "licences.json").read_text()   # only the hash is kept
    assert c.post("/session", headers={"X-FormBol-Key": key, "X-FormBol-Device": "pc1"}).status_code == 200

    data = c.get("/admin/api/shops", headers=admin).json()
    shyam = next(r for r in data["shops"] if r["id"] == sid)
    assert shyam["online"] == 1 and shyam["devices_seen"] == 1 and shyam["hint"] == "…" + key[-4:]
    assert data["totals"]["shops"] == 2 and data["totals"]["online"] == 1

    # pause blocks the shop, resume lets it back in
    c.post(f"/admin/api/shops/{sid}", json={"paused": True}, headers=admin)
    r = c.post("/session", headers={"X-FormBol-Key": key, "X-FormBol-Device": "pc1"})
    assert r.status_code == 402 and r.json()["detail"] == licence.PAUSED
    c.post(f"/admin/api/shops/{sid}", json={"paused": False, "until": "2999-03-01"}, headers=admin)
    assert c.post("/session", headers={"X-FormBol-Key": key, "X-FormBol-Device": "pc1"}).status_code == 200

    # a new key retires the old one
    new = c.post(f"/admin/api/shops/{sid}/new-key", headers=admin).json()
    assert c.post("/session", headers={"X-FormBol-Key": key, "X-FormBol-Device": "pc1"}).status_code == 402
    assert c.post("/session", headers={"X-FormBol-Key": new["key"], "X-FormBol-Device": "pc1"}).status_code == 200
    assert c.post("/admin/api/shops/nope/reset-devices", headers=admin).status_code == 404
    assert c.post(f"/admin/api/shops/{new['id']}", json={"until": "soon"}, headers=admin).status_code == 400


def test_admin_console_is_off_without_a_token(tmp_path, monkeypatch):
    monkeypatch.delenv("FORMBOL_ADMIN_TOKEN", raising=False)
    c = _client(monkeypatch, _store(tmp_path))
    assert c.get("/admin/api/shops", headers={"Authorization": "Bearer "}).status_code == 503


GOOD = {"X-FormBol-Key": "fb-good", "X-FormBol-Device": "pc1"}


def test_every_computer_must_send_its_id(tmp_path, monkeypatch):
    # hole: with the key but no computer id, the computer limit never counted the call
    c = _client(monkeypatch, _store(tmp_path, until="2999-01-01", devices=1))
    assert c.post("/session", headers=GOOD).status_code == 200
    r = c.post("/session", headers={"X-FormBol-Key": "fb-good"})
    assert r.status_code == 402 and r.json()["detail"] == licence.NO_DEVICE
    assert c.post("/session", headers={"X-FormBol-Key": "fb-good", "X-FormBol-Device": " "}).status_code == 402
    assert c.post("/session", headers={"X-FormBol-Key": "fb-good", "X-FormBol-Device": "x" * 500}).status_code == 402
    r = c.post("/session", headers={"X-FormBol-Key": "fb-good", "X-FormBol-Device": "pc2"})
    assert r.status_code == 402 and r.json()["detail"] == licence.TOO_MANY


def test_only_free_pages_skip_the_key(tmp_path, monkeypatch):
    # hardening: the gate used to list paid paths; now every path is paid unless it is on the free list
    c = _client(monkeypatch, _store(tmp_path, until="2999-01-01", devices=2))
    for path in ("/session", "/session/abc/state", "/citizen/ask", "/citizen/checklist"):
        assert c.post(path).status_code == 402, path
    assert c.get("/openapi.json").status_code == 402
    assert c.get("/docs").status_code == 402
    for path in ("/health", "/options", "/adapters", "/web/index.html", "/portal/caste.html", "/demo/panel"):
        assert c.get(path).status_code == 200, path
    sid = c.post("/session", headers=GOOD).json()["session_id"]
    assert c.get(f"/session/{sid}/state").status_code == 402          # a session id alone is not enough
    assert c.get(f"/session/{sid}/state", headers=GOOD).status_code == 200


def test_expired_and_paused_plans_stop_open_sessions(tmp_path, monkeypatch):
    p = _store(tmp_path, until="2999-01-01", devices=1)
    c = _client(monkeypatch, p)
    sid = c.post("/session", headers=GOOD).json()["session_id"]
    _store(tmp_path, until="2026-01-01", devices=1)                   # plan ran out while the panel was open
    r = c.get(f"/session/{sid}/state", headers=GOOD)
    assert r.status_code == 402 and r.json()["detail"] == licence.EXPIRED
    data = json.loads(p.read_text())
    data["keys"][licence.key_hash("fb-good")].update(until="2999-01-01", paused=True)
    p.write_text(json.dumps(data))
    assert c.post(f"/session/{sid}/turn", data={"text": "राम"}, headers=GOOD).json()["detail"] == licence.PAUSED


def test_phone_upload_stops_when_the_shop_plan_stops(tmp_path, monkeypatch):
    # hole: the phone link carries no key, so a paused or expired shop could keep sending photos
    monkeypatch.setenv("FORMBOL_PUBLIC_URL", "https://formbol.example")
    p = _store(tmp_path, until="2999-01-01", devices=1)
    c = _client(monkeypatch, p)
    sid = c.post("/session", headers=GOOD).json()["session_id"]
    c.post(f"/session/{sid}/consent", headers=GOOD)
    token = c.post(f"/session/{sid}/phone_link", headers=GOOD).json()["url"].rsplit("/", 1)[1]
    assert c.get(f"/p/{token}").status_code == 200
    data = json.loads(p.read_text())
    data["keys"][licence.key_hash("fb-good")]["paused"] = True
    p.write_text(json.dumps(data))
    r = c.post(f"/p/{token}/photo", files={"file": ("a.png", b"\x89PNG", "image/png")})
    assert r.status_code == 402 and r.json()["detail"] == licence.PAUSED
    assert c.get(f"/p/{token}").status_code == 410                    # and the link is gone


def test_without_licences_only_this_computer_or_a_named_demo_is_served(monkeypatch):
    # hole: with FORMBOL_LICENCES unset, anyone who could reach the server used it free
    monkeypatch.delenv("FORMBOL_OPEN", raising=False)
    import backend.app as appmod
    c = _client(monkeypatch)
    r = c.post("/session")                                            # TestClient is another computer
    assert r.status_code == 402 and r.json()["detail"] == licence.LOCKED
    assert c.post("/citizen/ask", data={"text": "पेंशन"}).status_code == 402
    assert c.get("/health").status_code == 200
    here = TestClient(appmod.app, client=("127.0.0.1", 5000))
    assert here.post("/session").status_code == 200                   # the laptop's own server
    assert here.post("/session", headers={"X-Forwarded-For": "203.0.113.9"}).status_code == 402   # via a proxy
    monkeypatch.setenv("FORMBOL_OPEN", "1")
    assert _client(monkeypatch).post("/session").status_code == 200   # docker compose local demo


def test_bound_computers_survive_a_restart(tmp_path):
    # gap: computers were counted in memory only, so a restart freed every shop's places
    p = _store(tmp_path, until="2999-01-01", devices=1)
    _, seat = licence.Licences(p).admit("fb-good", "pc1")
    restarted = licence.Licences(p)                                  # a fresh server process reads the file
    assert restarted.admit("fb-good", "pc2")[0] == licence.TOO_MANY
    assert restarted.admit("fb-good", "pc1", seat)[0] is None
    assert restarted.shops()[0]["devices_seen"] == 1
    assert "pc1" not in p.read_text() and seat not in p.read_text()  # ids and tokens are kept as hashes only


def test_a_copied_computer_id_is_stopped(tmp_path):
    # gap: the computer id is made by the extension, so copying it onto a second PC passed as the same computer
    lic = licence.Licences(_store(tmp_path, until="2999-01-01", devices=1))
    t0 = 1_000_000.0
    _, seat = lic.admit("fb-good", "pc1", now=t0)
    lic.admit("fb-good", "pc1", seat, now=t0 + 1)
    # copying only the id: the copy has no seat token
    assert lic.admit("fb-good", "pc1", now=t0 + 2)[0] == licence.COPIED
    assert lic.admit("fb-good", "pc1", seat, now=t0 + 3)[0] == licence.COPIED   # the place stays stopped
    lic.reset_devices(lic.shops()[0]["id"])                           # until the admin frees it


def test_a_copied_browser_profile_is_caught_once_both_are_used(tmp_path):
    lic = licence.Licences(_store(tmp_path, until="2999-01-01", devices=1))
    t0 = 1_000_000.0
    _, a = lic.admit("fb-good", "pc1", now=t0)
    lic.admit("fb-good", "pc1", a, now=t0 + 1)
    b = a                                                             # PC 2 is a full copy, token included
    assert lic.admit("fb-good", "pc1", b, now=t0 + 60)[0] is None     # within a few minutes it cannot be told apart
    _, a = lic.admit("fb-good", "pc1", a, now=t0 + licence.ROTATE_S + 1)   # PC 1 gets a new token
    lic.admit("fb-good", "pc1", a, now=t0 + licence.ROTATE_S + 2)
    assert lic.admit("fb-good", "pc1", b, now=t0 + licence.ROTATE_S + 60)[0] == licence.COPIED
    assert lic.shops()[0]["copied"] == 1


def test_one_computer_with_a_lost_answer_is_not_taken_for_a_copy(tmp_path):
    lic = licence.Licences(_store(tmp_path, until="2999-01-01", devices=1))
    t0 = 1_000_000.0
    lic.admit("fb-good", "pc1", now=t0)                               # first answer never arrived
    _, a = lic.admit("fb-good", "pc1", now=t0 + 5)                    # asks again without a token
    lic.admit("fb-good", "pc1", a, now=t0 + 6)
    t = t0 + licence.ROTATE_S + 10
    lost = lic.admit("fb-good", "pc1", a, now=t)[1]                   # new token, but its answer is lost
    assert lost and lic.admit("fb-good", "pc1", a, now=t + 2) == (None, None)    # calls that crossed
    reason, fresh = lic.admit("fb-good", "pc1", a, now=t + 60)        # tries again later with the old one
    assert reason is None and fresh and fresh != lost
    assert lic.admit("fb-good", "pc1", fresh, now=t + 61)[0] is None
    assert lic.admit("fb-good", "pc1", lost, now=t + 120)[0] == licence.COPIED   # the lost token is now stale


def test_a_client_that_never_sends_its_token_is_stopped(tmp_path):
    lic = licence.Licences(_store(tmp_path, until="2999-01-01", devices=1))
    t0 = 1_000_000.0
    lic.admit("fb-good", "pc1", now=t0)
    assert lic.admit("fb-good", "pc1", now=t0 + licence.FIRST_S + 1)[0] == licence.COPIED


def test_server_hands_out_and_checks_seat_tokens(tmp_path, monkeypatch):
    c = _client(monkeypatch, _store(tmp_path, until="2999-01-01", devices=1))
    r = c.post("/session", headers=GOOD)
    seat = r.headers["X-FormBol-Seat"]
    assert c.post("/session", headers={**GOOD, "X-FormBol-Seat": seat}).status_code == 200
    r = c.post("/session", headers={**GOOD, "X-FormBol-Seat": "fb-made-up"})
    assert r.status_code == 402 and r.json()["detail"] == licence.COPIED
