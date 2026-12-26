"""Private pages stay private, sessions can't be forged, and stored text can't run as code."""

import re
import time
from unittest.mock import patch

import pytest

import security
from tests.test_routes import _extract_json_data, _make_app_row

APPLICATION = {"company_name": "Acme", "position": "Analyst"}
PUBLIC = {
    "/", "/about", "/projects", "/projects/insightagent", "/projects/portfolio", "/experience/vyapar",
    "/blog", "/contact", "/health", "/collect", "/admin/login", "/admin/logout", "/admin/panel", "/static",
}


@pytest.fixture(autouse=True)
def _fresh_limits():
    # There's no database in tests, so login uses its in-memory fallback.
    security.rate_limit_store.clear()
    yield
    security.rate_limit_store.clear()


def login(client, password="testpass", redirect_to="/admin", **headers):
    return client.post("/admin/login", data={"password": password, "redirect_to": redirect_to},
                       headers=headers, follow_redirects=False)


def as_owner(cookie):
    return {"cookie": f"auth={cookie}"}


# ─── Private routes ───

def _all_routes(routes):
    for route in routes:
        if hasattr(route, "path"):
            yield route
        nested = getattr(getattr(route, "original_router", None), "routes", None)
        if nested:
            yield from _all_routes(nested)


def test_every_route_is_public_on_purpose_or_needs_login(client):
    from main import app
    private = [r for r in _all_routes(app.routes) if r.path not in PUBLIC]
    assert len(private) >= 11, "route discovery is broken"
    form = {**APPLICATION, "application_id": 1, "outcome": "pending", "ignore": "true",
            "jd_text": "x" * 30, "resume_text": "x" * 30}
    for route in private:
        path = route.path.replace("{application_id}", "1")
        for method in route.methods - {"HEAD"}:
            resp = client.request(method, path, data=form if method == "POST" else None, follow_redirects=False)
            shows_login = resp.status_code == 200 and 'action="/admin/login"' in resp.text
            assert shows_login or resp.status_code == 403, (method, path, resp.status_code)


def test_api_reference_is_off(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


# ─── Login and sessions ───

def test_session_cookie_flags_and_login(client):
    resp = login(client, **{"x-forwarded-proto": "https"})
    assert resp.status_code == 303
    cookie = next(c for c in resp.headers.get_list("set-cookie") if c.startswith("auth="))
    for flag in ("HttpOnly", "Secure", "SameSite=strict", "Max-Age=43200"):
        assert flag in cookie


def test_forged_or_expired_sessions_are_refused(client, valid_auth_cookie):
    expires, signature = valid_auth_cookie.split(".")
    past = str(int(time.time()) - 1)
    for cookie in ("", ".", "x", f"{int(expires) + 999}.{signature}", f"{expires}.", f"{expires}.{'0' * 64}",
                   f"{past}.{security._sign_session(past)}"):
        assert 'action="/admin/login"' in client.get("/admin", headers=as_owner(cookie)).text, cookie
    assert 'action="/admin/application"' in client.get("/admin", headers=as_owner(valid_auth_cookie)).text


def test_changing_the_password_ends_sessions(client, valid_auth_cookie):
    with patch("security.PASSWORD_HASH", "another-hash"):
        assert 'action="/admin/login"' in client.get("/admin", headers=as_owner(valid_auth_cookie)).text


def test_repeated_wrong_passwords_are_blocked(client):
    assert [login(client, "wrong").status_code for _ in range(6)] == [401] * 5 + [429]
    assert login(client).status_code == 429


@pytest.mark.parametrize("configured, status", [("", 503), ("not-a-hash", 401)])
def test_nobody_can_log_in_without_a_valid_hash(client, configured, status):
    with patch("security.PASSWORD_HASH", configured):
        for guess in ("changeme", configured or " "):
            resp = login(client, guess)
            assert resp.status_code == status
            assert "auth=" not in resp.headers.get("set-cookie", "")


@pytest.mark.parametrize("target, expected", [
    ("/dashboard", "/dashboard"),
    ("/admin/context/12", "/admin/context/12"),
    ("https://evil.example", "/admin"),
    ("//evil.example", "/admin"),
    ("/\\evil.example", "/admin"),
    ("/dashboard\n", "/admin"),
])
def test_login_only_redirects_to_private_pages(client, target, expected):
    assert login(client, redirect_to=target).headers["location"] == expected


# ─── Every request ───

def test_posts_from_other_sites_are_refused(client, valid_auth_cookie):
    with patch("routers.tracking.save_application", return_value={"id": 1}) as save:
        for headers in ({"origin": "https://evil.example"}, {"origin": "null"}, {"sec-fetch-site": "cross-site"}):
            resp = client.post("/generate-ref", data=APPLICATION, headers={**as_owner(valid_auth_cookie), **headers})
            assert resp.status_code == 403
        assert not save.called
        resp = client.post("/generate-ref", data=APPLICATION,
                           headers={**as_owner(valid_auth_cookie), "origin": "http://testserver"})
        assert resp.status_code == 200


def test_security_headers_and_no_cors(client):
    resp = client.get("/", headers={"x-forwarded-proto": "https", "origin": "https://evil.example"})
    assert "max-age=31536000" in resp.headers["strict-transport-security"]
    assert resp.headers["x-frame-options"] == "DENY"
    assert "access-control-allow-origin" not in resp.headers
    policy = resp.headers["content-security-policy"]
    assert "'unsafe-inline'" not in policy.split("script-src")[1].split(";")[0]
    assert client.get("/admin").headers["cache-control"] == "no-store"


def test_http_goes_to_https(client):
    resp = client.get("/about?x=1", headers={"x-forwarded-proto": "http"}, follow_redirects=False)
    assert resp.status_code == 308
    assert resp.headers["location"] == "https://testserver/about?x=1"


def test_large_bodies_and_floods_are_refused(client):
    assert client.post("/collect", content=b"x" * 1_000_001).status_code == 413
    codes = [client.get("/health").status_code for _ in range(security.MAX_REQUESTS_PER_MINUTE + 1)]
    assert codes[-1] == 429


# ─── Input ───

@patch("routers.intelligence.get_cached_insights", return_value=[{"headline": "</script><b>"}])
@patch("services.fit.repository.get_dashboard_fit_summary")
def test_stored_text_cannot_close_the_script(mock_summary, mock_insights, client, valid_auth_cookie):
    attack = "</script><script>alert(1)</script>"
    mock_summary.return_value = [{**_make_app_row(), "position": attack}]
    for path in ("/dashboard", "/insights"):
        text = client.get(path, headers=as_owner(valid_auth_cookie)).text
        assert "alert(1)</script>" not in text
        assert "</script><b>" not in text
        assert _extract_json_data(text)[0]["position"] == attack


@pytest.mark.parametrize("bad", ["2026-02-30", "0001-01-01", "tomorrow", "2026-01-01'; DROP TABLE visits"])
def test_impossible_dates_are_refused(client, valid_auth_cookie, bad):
    resp = client.post("/generate-ref", data={**APPLICATION, "date_applied": bad}, headers=as_owner(valid_auth_cookie))
    assert resp.status_code == 400


def test_inline_scripts_all_carry_the_nonce(client, valid_auth_cookie):
    with patch("services.fit.repository.get_dashboard_fit_summary", return_value=[]):
        for path in ("/", "/admin", "/dashboard", "/visitors", "/insights"):
            resp = client.get(path, headers=as_owner(valid_auth_cookie))
            nonce = re.search(r"'nonce-([^']+)'", resp.headers["content-security-policy"])[1]
            tags = re.findall(r"<script[^>]*>", resp.text)
            assert all(f'nonce="{nonce}"' in tag or 'src="/static/' in tag for tag in tags), (path, tags)
            assert not re.search(r"<[^>]+\son(click|change|load|error)=", resp.text), path
