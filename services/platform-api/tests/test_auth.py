from tests.conftest import PASSWORD, Api, signup_login


def test_signup_login_me(app):
    api = signup_login(app, "dana@example.com", "Dana")
    r = api.get("auth/me", org=None)
    assert r.status_code == 200
    assert r.json()["user"]["email"] == "dana@example.com"
    assert r.json()["memberships"] == []
    assert r.json()["is_platform_operator"] is False
    assert api.get("platform/jobs", org=None).status_code == 403


def test_session_cookie_flags(app):
    api = Api(app, "flags@example.com")
    api.post("auth/signup", {"email": api.email, "password": PASSWORD, "full_name": "F"}, org=None)
    r = api.post("auth/login", {"email": api.email, "password": PASSWORD}, org=None)
    cookies = r.headers.get_list("set-cookie")
    session = next(c for c in cookies if c.startswith("of_session="))
    csrf = next(c for c in cookies if c.startswith("of_csrf="))
    assert "HttpOnly" in session and "SameSite=lax" in session
    assert "HttpOnly" not in csrf


def test_duplicate_signup_and_weak_password(app):
    signup_login(app, "dup@example.com")
    api = Api(app, "x")
    r = api.post(
        "auth/signup",
        {"email": "DUP@example.com", "password": PASSWORD, "full_name": "X"},
        org=None,
    )
    assert r.status_code == 409  # citext: case-insensitive uniqueness
    r = api.post(
        "auth/signup",
        {"email": "weak@example.com", "password": "short", "full_name": "X"},
        org=None,
    )
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


def test_wrong_password_and_lockout(app):
    signup_login(app, "lock@example.com")
    api = Api(app, "lock@example.com")
    for _ in range(5):
        r = api.post("auth/login", {"email": "lock@example.com", "password": "nope"}, org=None)
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "invalid_credentials"
    r = api.post("auth/login", {"email": "lock@example.com", "password": PASSWORD}, org=None)
    assert r.status_code == 429


def test_unknown_user_gets_same_error(app):
    api = Api(app, "ghost@example.com")
    r = api.post("auth/login", {"email": "ghost@example.com", "password": "x"}, org=None)
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_credentials"


def test_unauthenticated(app):
    api = Api(app, "anon")
    assert api.get("auth/me", org=None).status_code == 401


def test_csrf_required_for_unsafe_methods(app):
    api = signup_login(app)
    r = api.post(
        "organizations",
        {"name": "A", "slug": "acme-csrf", "timezone": "UTC", "currency": "EUR"},
        org=None,
        csrf=False,
    )
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
    r = api.post(
        "organizations",
        {"name": "A", "slug": "acme-csrf", "timezone": "UTC", "currency": "EUR"},
        org=None,
        headers={"X-CSRF-Token": "bad"},
    )
    assert r.status_code == 403


def test_logout_revokes_session(app):
    api = signup_login(app)
    stolen = dict(api.client.cookies)
    assert api.post("auth/logout", org=None).status_code == 204
    other = Api(app, api.email)
    other.client.cookies.update(stolen)
    assert other.get("auth/me", org=None).status_code == 401


def test_logout_all(app):
    a = signup_login(app, "multi@example.com")
    b = Api(app, a.email)
    r = b.post("auth/login", {"email": a.email, "password": PASSWORD}, org=None)
    b.csrf = r.json()["csrf_token"]
    assert a.post("auth/logout-all", org=None).status_code == 204
    assert b.get("auth/me", org=None).status_code == 401


def test_correlation_id_and_error_schema(app):
    api = Api(app, "anon")
    r = api.get("auth/me", org=None, headers={"X-Request-ID": "trace-123"})
    assert r.headers["X-Request-ID"] == "trace-123"
    assert r.json()["error"]["correlation_id"] == "trace-123"


def test_body_size_limit(app):
    api = Api(app, "anon")
    r = api.client.post(
        "/api/v1/auth/signup",
        content=b"x" * 2_000_000,
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 413
