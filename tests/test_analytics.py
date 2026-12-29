"""Who gets tracked: every visitor, but not bots or the owner's own browsers."""

from unittest.mock import patch
from uuid import uuid4

import pytest

BROWSER = {"user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/140.0 Safari/537.36"}


@pytest.fixture()
def cursor():
    """Stand-in database that reports every page view as saved, with no application."""
    with patch("routers.analytics.get_cursor") as get_cursor:
        cur = get_cursor.return_value.__enter__.return_value
        cur.fetchone.return_value = {"visitor_id": "v1", "session_id": "s1", "ref_code": None}
        yield cur


def send(client, headers=BROWSER, **fields):
    return client.post("/collect", json={"view_id": str(uuid4()), "path": "/", **fields}, headers=headers)


def test_visitor_without_a_link_is_saved(client, cursor):
    resp = send(client)
    assert resp.status_code == 204
    assert cursor.execute.called
    assert "visitor=v1" in resp.headers["set-cookie"]


def test_unknown_event_names_are_dropped(client, cursor):
    send(client, events=[{"name": "contact_click", "label": "email"}, {"name": "other", "label": "x"}])
    saved = [c.args[1][1] for c in cursor.execute.call_args_list if "page_events" in c.args[0]]
    assert saved == ["contact_click"]


@pytest.mark.parametrize("headers", [
    {**BROWSER, "cookie": "portfolio_owner=true"},
    {"user-agent": "Mozilla/5.0 (compatible; Googlebot/2.1)"},
    {"user-agent": ""},
])
def test_owner_and_bots_are_not_saved(client, cursor, headers):
    assert send(client, headers=headers).status_code == 204
    assert not cursor.execute.called


def test_tracker_is_not_loaded_for_owner(client):
    assert "track.js" in client.get("/").text
    assert "track.js" not in client.get("/", headers={"cookie": "portfolio_owner=true"}).text


def test_login_stops_tracking_this_browser_for_over_a_year(client):
    resp = client.post("/admin/login", data={"password": "testpass"}, follow_redirects=False)
    cookie = next(c for c in resp.headers.get_list("set-cookie") if c.startswith("portfolio_owner"))
    assert "Max-Age=34560000" in cookie
    assert "SameSite=lax" in cookie


@pytest.mark.parametrize("owner_cookie, asked", [("", True), ("; portfolio_owner=true", False)])
def test_a_browser_that_is_set_up_is_not_asked_again(client, valid_auth_cookie, owner_cookie, asked):
    with patch("routers.analytics._load_sessions", return_value=[]), \
         patch("routers.analytics.recent_logins", return_value=[]):
        text = client.get("/visitors", headers={"cookie": f"auth={valid_auth_cookie}{owner_cookie}"}).text
    assert ("/visitors/this-browser" in text) is asked
    assert ("This browser is set up" in text) is not asked


def test_visitors_page_needs_login(client):
    with patch("routers.analytics._load_sessions") as load:
        assert "password" in client.get("/visitors").text
        assert not load.called
    assert client.post("/visitors/this-browser", data={"ignore": "true"}).status_code == 403
