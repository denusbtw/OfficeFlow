"""End-to-end smoke setup against a running API (see README).

Env: OF_API (default http://127.0.0.1:8800/api/v1), OF_HOOK_URL (URL the
*worker* can reach, default http://127.0.0.1:9911/hook), OF_STATE_DIR (where the
receiver reads the secret and this script writes state.json, default /tmp/smoke).
"""
import json, os, sys, time
from datetime import UTC, datetime, timedelta
import httpx

B = os.environ.get("OF_API", "http://127.0.0.1:8800/api/v1")
HOOK = os.environ.get("OF_HOOK_URL", "http://127.0.0.1:9911/hook")
STATE = os.environ.get("OF_STATE_DIR", "/tmp/smoke")
os.makedirs(STATE, exist_ok=True)
st = {}
def show(label, r, expect):
    ok = r.status_code == expect
    print(f"{'OK ' if ok else 'BAD'} {label}: {r.status_code}" + ("" if ok else f" {r.text[:300]}"))
    return r

c = httpx.Client(trust_env=False, timeout=10)
email = f"alice-{int(time.time())}@example.com"
show("signup", c.post(f"{B}/auth/signup", json={"email": email, "password": "correct horse battery staple", "full_name": "Alice"}), 201)
r = show("login", c.post(f"{B}/auth/login", json={"email": email, "password": "correct horse battery staple"}), 200)
csrf = r.json()["csrf_token"]; uid = r.json()["user"]["id"]
h = {"X-CSRF-Token": csrf}
r = show("create org", c.post(f"{B}/organizations", json={"name": "Smoke", "slug": f"smoke-{int(time.time())}", "timezone": "Europe/Kyiv", "currency": "UAH"}, headers=h), 201)
org = r.json()["id"]; h["X-Organization-Id"] = org
show("me", c.get(f"{B}/auth/me"), 200)
show("csrf enforced", c.post(f"{B}/departments", json={"name": "x"}, headers={"X-Organization-Id": org}), 403)

r = show("webhook create", c.post(f"{B}/webhooks", headers=h, json={"url": HOOK, "event_types": ["events.event_published", "events.event_cancelled", "events.event_reminder", "food.session_locked"]}), 201)
sub = r.json()["id"]; open(f"{STATE}/secret", "w").write(r.json()["secret"])
show("webhook ping", c.post(f"{B}/webhooks/{sub}/ping", headers=h), 202)

r = show("token create", c.post(f"{B}/api-tokens", headers=h, json={"name": "n8n", "scopes": ["events.create", "events.publish", "events.view_organization"], "expires_in_days": 7}), 201)
tok = r.json()["token"]; tok_id = r.json()["id"]
bot = httpx.Client(trust_env=False, timeout=10, headers={"Authorization": f"Bearer {tok}"})
tid = next(t["id"] for t in c.get(f"{B}/event-templates", headers=h).json() if t["key"] == "training")
now = datetime.now(UTC)
start = (now + timedelta(seconds=90)).replace(microsecond=0)
r = show("token: create event (no csrf, no org header)", bot.post(f"{B}/events", json={"title": "Smoke training", "template_id": tid, "starts_at": start.isoformat(), "ends_at": (start + timedelta(minutes=2)).isoformat()}), 201)
eid = r.json()["id"]
show("token: invite alice", bot.post(f"{B}/events/{eid}/invitations", json={"user_ids": [uid]}), 200)
show("token: publish", bot.post(f"{B}/events/{eid}/publish"), 200)
show("alice rsvp", c.post(f"{B}/events/{eid}/rsvp", headers=h, json={"status": "ACCEPTED"}), 200)
show("token: /auth/me is people-only", bot.get(f"{B}/auth/me"), 401)
show("token: cannot list tokens", bot.get(f"{B}/api-tokens"), 403)
show("token: no vendor scope", bot.post(f"{B}/food/vendors", json={"name": "X", "kind": "RESTAURANT", "currency": "UAH"}), 403)

r = show("vendor", c.post(f"{B}/food/vendors", headers=h, json={"name": "Pizzeria", "kind": "RESTAURANT", "currency": "UAH", "integration": "SIMULATED"}), 201)
vid = r.json()["id"]
r = show("menu item", c.post(f"{B}/food/vendors/{vid}/menu", headers=h, json={"name": "Margherita", "price_minor": 30000}), 201)
item = r.json()["id"]
deadline = (now + timedelta(seconds=75)).isoformat()
r = show("food session", c.post(f"{B}/food/sessions", headers=h, json={"title": "Lunch", "vendor_ids": [vid], "vendor_policy": "SINGLE", "funding": "COMPANY", "deadline_at": deadline}), 201)
fid = r.json()["id"]
show("order", c.put(f"{B}/food/sessions/{fid}/my-order", headers=h, json={"lines": [{"menu_item_id": item, "quantity": 1}]}), 200)
r = show("empty food session", c.post(f"{B}/food/sessions", headers=h, json={"title": "Empty", "vendor_ids": [vid], "vendor_policy": "SINGLE", "funding": "COMPANY", "deadline_at": deadline}), 201)
json.dump({"email": email, "csrf": csrf, "org": org, "uid": uid, "sub": sub, "tok": tok, "tok_id": tok_id, "eid": eid, "fid": fid, "fid_empty": r.json()["id"], "cookies": dict(c.cookies)}, open(f"{STATE}/state.json", "w"))
print("setup done at", datetime.now(UTC).isoformat(), "event start", start.isoformat(), "deadline", deadline)
