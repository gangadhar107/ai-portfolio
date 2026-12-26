"""
First-party visitor analytics: one row per page view, plus what was seen and clicked.

track.js posts the full state of a page view to /collect, several times as it changes.
The owner's browsers and known bots are never stored. IP addresses are never stored.
"""

import html
import re
import secrets
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Form, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from database import get_cursor
from routers import tracking
from security import get_client_ip, is_https, is_logged_in, is_rate_limited, recent_logins, set_owner_cookie

router = APIRouter()
templates = Jinja2Templates(directory="templates")

VISITOR_COOKIE = "visitor"
SESSION_COOKIE = "visit_session"
VISITOR_MAX_AGE = 395 * 24 * 3600
SESSION_MAX_AGE = 30 * 60
MAX_SENDS_PER_MINUTE = 120
EVENT_NAMES = {"section_seen", "project_seen", "contact_click", "outbound_click"}
BOT_PATTERN = re.compile(
    r"bot\b|crawl|spider|slurp|headless|facebookexternalhit|scanner|monitor|python|curl|wget", re.I
)


class Event(BaseModel):
    name: str = Field(max_length=40)
    label: str = Field(max_length=200)


class PageView(BaseModel):
    view_id: UUID
    path: str = Field(max_length=200, pattern=r"^/")
    referrer: str = Field("", max_length=500)
    ref: str = Field("", max_length=32)
    utm_source: str = Field("", max_length=100)
    utm_medium: str = Field("", max_length=100)
    utm_campaign: str = Field("", max_length=100)
    active_seconds: int = Field(0, ge=0, le=6 * 60 * 60)
    max_scroll: int = Field(0, ge=0, le=100)
    events: list[Event] = Field(default_factory=list, max_length=50)


def _referrer_host(referrer: str, request: Request) -> str | None:
    """Host the visitor came from, or None for direct visits and moves within the site."""
    try:
        host = urlsplit(referrer).hostname
    except ValueError:
        return None
    return host if host and host != request.url.hostname else None


def _device(user_agent: str) -> str:
    if re.search(r"ipad|tablet", user_agent, re.I):
        return "tablet"
    return "mobile" if re.search(r"mobi|android|iphone", user_agent, re.I) else "desktop"


@router.post("/collect", status_code=204)
def collect(view: PageView, request: Request):
    response = Response(status_code=204)
    user_agent = request.headers.get("user-agent", "")
    if not user_agent or BOT_PATTERN.search(user_agent) or tracking._is_internal_visit(request):
        return response
    if is_rate_limited(get_client_ip(request), "collect", MAX_SENDS_PER_MINUTE):
        return response

    visitor_id = request.cookies.get(VISITOR_COOKIE, "")[:64] or secrets.token_urlsafe(16)
    session_id = request.cookies.get(SESSION_COOKIE, "")[:64] or secrets.token_urlsafe(16)
    referrer_host = _referrer_host(view.referrer, request)

    try:
        with get_cursor() as cur:
            # Without a link code of its own, a page view keeps the last one this visitor used.
            # That way, moving between pages or coming back later doesn't lose the application.
            cur.execute(
                """
                INSERT INTO page_views (
                    view_id, visitor_id, session_id, ref_code, path, referrer_host,
                    utm_source, utm_medium, utm_campaign, device, country,
                    active_seconds, max_scroll
                )
                VALUES (
                    %(view_id)s, %(visitor_id)s, %(session_id)s,
                    COALESCE(
                        (SELECT ref_code FROM ref_codes WHERE ref_code = %(ref)s AND is_active),
                        (SELECT ref_code FROM page_views
                         WHERE visitor_id = %(visitor_id)s AND ref_code IS NOT NULL
                         ORDER BY started_at DESC LIMIT 1)
                    ),
                    %(path)s, %(referrer_host)s, %(utm_source)s, %(utm_medium)s, %(utm_campaign)s,
                    %(device)s, %(country)s, %(active_seconds)s, %(max_scroll)s
                )
                ON CONFLICT (view_id) DO UPDATE SET
                    active_seconds = GREATEST(page_views.active_seconds, EXCLUDED.active_seconds),
                    max_scroll = GREATEST(page_views.max_scroll, EXCLUDED.max_scroll)
                RETURNING visitor_id, session_id, ref_code
                """,
                {
                    "view_id": view.view_id,
                    "visitor_id": visitor_id,
                    "session_id": session_id,
                    "ref": view.ref,
                    "path": view.path,
                    "referrer_host": referrer_host,
                    "utm_source": view.utm_source or None,
                    "utm_medium": view.utm_medium or None,
                    "utm_campaign": view.utm_campaign or None,
                    "device": _device(user_agent),
                    "country": request.headers.get("x-vercel-ip-country", "")[:2] or None,
                    "active_seconds": view.active_seconds,
                    "max_scroll": view.max_scroll,
                },
            )
            # The stored ids win: an early repeat send can arrive before the cookies are set.
            saved = cur.fetchone()
            for event in view.events:
                if event.name in EVENT_NAMES:
                    cur.execute(
                        """
                        INSERT INTO page_events (view_id, name, label) VALUES (%s, %s, %s)
                        ON CONFLICT (view_id, name, label) DO NOTHING
                        """,
                        (view.view_id, event.name, event.label),
                    )
    except Exception as e:
        print(f"[Analytics] collect error: {type(e).__name__}: {e}")
        return response

    if saved["ref_code"]:
        tracking.log_visit(
            saved["ref_code"],
            request,
            visit_token=saved["session_id"],
            referrer_host=referrer_host,
            utm_source=view.utm_source,
            utm_medium=view.utm_medium,
        )

    secure = is_https(request)
    for name, value, max_age in (
        (VISITOR_COOKIE, saved["visitor_id"], VISITOR_MAX_AGE),
        (SESSION_COOKIE, saved["session_id"], SESSION_MAX_AGE),
    ):
        response.set_cookie(name, value, max_age=max_age, httponly=True, samesite="lax", secure=secure)
    return response


def mark_past_visits_internal(request: Request):
    """Hide what this browser did before it was marked as the owner's."""
    visitor_id = request.cookies.get(VISITOR_COOKIE)
    if not visitor_id:
        return
    try:
        with get_cursor() as cur:
            cur.execute("UPDATE page_views SET is_internal = TRUE WHERE visitor_id = %s", (visitor_id,))
            cur.execute(
                """
                UPDATE visits SET is_internal = TRUE
                WHERE visit_token IN (SELECT session_id FROM page_views WHERE visitor_id = %s)
                """,
                (visitor_id,),
            )
    except Exception as e:
        print(f"[Analytics] could not mark past visits: {type(e).__name__}: {e}")


def _load_sessions(days: int) -> list[dict]:
    """Visits in the last N days, newest first, each with its pages in order."""
    with get_cursor() as cur:
        cur.execute(
            """
            SELECT p.*, a.company_name, a.position,
                   COALESCE(e.events, '[]'::json) AS events
            FROM page_views p
            LEFT JOIN ref_codes rc ON rc.ref_code = p.ref_code
            LEFT JOIN applications a ON a.id = rc.application_id
            LEFT JOIN LATERAL (
                SELECT json_agg(json_build_object('name', name, 'label', label) ORDER BY id) AS events
                FROM page_events WHERE view_id = p.view_id
            ) e ON TRUE
            WHERE NOT p.is_internal AND p.started_at >= NOW() - make_interval(days => %s)
            ORDER BY p.started_at
            """,
            (days,),
        )
        rows = cur.fetchall()

    sessions: dict[str, dict] = {}
    for row in rows:
        session = sessions.setdefault(row["session_id"], {
            "visitor_id": row["visitor_id"],
            "started_at": row["started_at"],
            "device": row["device"],
            "country": row["country"],
            "source": row["utm_source"] or row["referrer_host"] or "direct",
            "company": None,
            "position": None,
            "active_seconds": 0,
            "pages": [],
        })
        if row["company_name"]:
            # Applications are stored HTML-escaped, and the template escapes again.
            session["company"] = html.unescape(row["company_name"])
            session["position"] = html.unescape(row["position"])
        session["active_seconds"] += row["active_seconds"]
        session["pages"].append(row)
    return list(reversed(sessions.values()))


@router.get("/visitors")
def visitors_page(request: Request, days: int = 30):
    if not is_logged_in(request):
        return templates.TemplateResponse(request, "admin_login.html", {"redirect_to": "/visitors"})

    days = min(max(days, 1), 365)
    sessions, logins, error = [], [], None
    try:
        sessions = _load_sessions(days)
        logins = recent_logins()
    except Exception as e:
        error = f"{type(e).__name__}: {str(e)[:200]}"

    return templates.TemplateResponse(request, "visitors.html", {
        "days": days,
        "error": error,
        "sessions": sessions,
        "logins": logins,
        "visitor_count": len({s["visitor_id"] for s in sessions}),
        "from_applications": sum(1 for s in sessions if s["company"]),
        "contacted": sum(
            1 for s in sessions
            if any(e["name"] == "contact_click" for p in s["pages"] for e in p["events"])
        ),
        "ignored": request.cookies.get("portfolio_owner") == "true",
    })


@router.post("/visitors/this-browser")
def set_this_browser(request: Request, ignore: bool = Form(...)):
    if not is_logged_in(request):
        raise HTTPException(status_code=403, detail="Access denied")
    response = RedirectResponse(url="/visitors", status_code=303)
    if ignore:
        mark_past_visits_internal(request)
        set_owner_cookie(response, request)
    else:
        response.delete_cookie("portfolio_owner")
    # Either way this browser starts fresh, so test visits don't join the hidden ones.
    response.delete_cookie(VISITOR_COOKIE)
    response.delete_cookie(SESSION_COOKIE)
    return response
