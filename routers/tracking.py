"""
Tracking Router — Phase 2 + Security (Phase 5)
Handles ref code generation, visit logging, admin panel, and dashboard.
Login, sessions and rate limits live in security.py.
"""

import os
import re
import json
import html
import secrets
import string
import urllib.request as urlrequest
import urllib.parse as urlparse
from datetime import date, datetime, timedelta, timezone
from fastapi import APIRouter, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
import security
from database import get_cursor
from security import (
    LOGIN_WINDOW_MINUTES, check_password, finish_login, get_client_ip, is_logged_in,
    send_owner_email, set_owner_cookie, set_session_cookie, start_login,
)


# ─── Input Validation ───

def _clean(text: str, max_length: int = 200) -> str:
    """
    Trim user input. It's stored as typed, and pages escape it when they show it.
    Older rows were stored already escaped, so html.unescape() is used when reading.
    """
    return text.strip()[:max_length] if text else text

def _validate_application_input(company: str, position: str):
    """Validate required fields for application submission."""
    if not company or len(company.strip()) < 2:
        raise HTTPException(status_code=400, detail="Company name must be at least 2 characters")
    if not position or len(position.strip()) < 2:
        raise HTTPException(status_code=400, detail="Position must be at least 2 characters")
    if len(company) > 200:
        raise HTTPException(status_code=400, detail="Company name too long (max 200 chars)")
    if len(position) > 200:
        raise HTTPException(status_code=400, detail="Position too long (max 200 chars)")

def _validate_date(value: str, field: str) -> str:
    """Accept only a real calendar date near the present, as YYYY-MM-DD."""
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        parsed = None
    if parsed is None or not 2000 <= parsed.year <= 2100:
        raise HTTPException(status_code=400, detail=f"{field} must be a real date (YYYY-MM-DD)")
    return parsed.isoformat()

V12_OUTREACH_CHANNELS = {"cold_founder_email", "hr_email", "linkedin_dm", "linkedin_job", "portal_apply", "referral"}
# Only these involve a person. For the emails, the channel already says who.
CONTACT_CHANNELS = {"cold_founder_email", "hr_email", "linkedin_dm", "referral"}
CONTACT_ROLE_BY_CHANNEL = {"cold_founder_email": "founder", "hr_email": "hr"}
V12_CONTACT_PERSONS = {"founder", "hr", "hiring_manager", "unknown"}
V12_ROLE_CATEGORIES = {"product_analyst", "data_analyst", "apm", "founders_office", "ai_engineer", "business_analyst", "other"}
V12_FOLLOW_UP_RESPONSES = {"no_response", "positive", "negative", "interview_scheduled"}

MAX_CONTEXT_CHARS = 30_000

router = APIRouter()
templates = Jinja2Templates(directory="templates")

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8000")

LOGIN_REDIRECTS = re.compile(r"/(admin|admin/resume|dashboard|visitors|insights|admin/context/[0-9]+)")


def _is_internal_visit(request: Request) -> bool:
    excluded = [ip.strip() for ip in os.getenv("EXCLUDED_IPS", "").split(",") if ip.strip()]
    if request.cookies.get("portfolio_owner") == "true":
        return True
    ip = get_client_ip(request)
    return ip in excluded

def _parse_ga_client_id(request: Request) -> str | None:
    ga_cookie = request.cookies.get("_ga")
    if not ga_cookie:
        return None
    parts = [p for p in ga_cookie.split(".") if p]
    if len(parts) < 4:
        return None
    return f"{parts[-2]}.{parts[-1]}"

def _fire_ga4_recruiter_visit_event(
    *,
    request: Request,
    ref_code: str,
    company_name: str,
    position: str,
    is_return_visit: bool,
    visit_source: str,
    utm_source: str | None,
    utm_medium: str | None,
):
    measurement_id = os.getenv("GA4_MEASUREMENT_ID", "").strip()
    api_secret = os.getenv("GA4_API_SECRET", "").strip()
    if not measurement_id or not api_secret:
        print("[GA4] GA4_MEASUREMENT_ID/GA4_API_SECRET not set — skipping server event")
        return

    client_id = _parse_ga_client_id(request)
    if not client_id:
        print("[GA4] _ga cookie missing/unparseable — skipping server event")
        return

    endpoint = f"https://www.google-analytics.com/mp/collect?{urlparse.urlencode({'measurement_id': measurement_id, 'api_secret': api_secret})}"
    payload = {
        "client_id": client_id,
        "events": [{
            "name": "recruiter_visit",
            "params": {
                "ref_code": ref_code,
                "company": company_name,
                "position": position,
                "is_return_visit": is_return_visit,
                "visit_source": visit_source,
                "utm_source": utm_source or "",
                "utm_medium": utm_medium or "",
            }
        }]
    }

    try:
        data = json.dumps(payload).encode("utf-8")
        req = urlrequest.Request(
            endpoint,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlrequest.urlopen(req, timeout=2) as resp:
            if resp.status >= 400:
                print(f"[GA4] Event failed: HTTP {resp.status}")
    except Exception as e:
        print(f"[GA4] Event error: {e}")


# ─── Core Functions ───

def generate_ref_code() -> str:
    """
    Generate a unique 8-character alphanumeric ref code.
    Uses Python secrets module for cryptographic randomness.
    Checks database to guarantee uniqueness.
    """
    alphabet = string.ascii_lowercase + string.digits
    while True:
        code = ''.join(secrets.choice(alphabet) for _ in range(8))
        # Check uniqueness
        with get_cursor() as cur:
            cur.execute("SELECT id FROM ref_codes WHERE ref_code = %s", (code,))
            if cur.fetchone() is None:
                return code


def save_application(company_name: str, position: str, person_name: str = None, 
                     notes: str = None, date_applied: str = None,
                     outreach_channel: str | None = None,
                     contact_person: str | None = None,
                     role_category: str | None = None,
                     followed_up: bool = False,
                     follow_up_date: str | None = None,
                     follow_up_response: str | None = None,
                     rejection_reason: str | None = None) -> dict:
    """
    Save a new job application and generate its ref code.
    Inserts into both applications and ref_codes tables in sequence.
    Returns dict with application details and generated ref link.
    """
    applied_date = _validate_date(date_applied, "Date applied") if date_applied else date.today().isoformat()

    if outreach_channel and outreach_channel not in V12_OUTREACH_CHANNELS:
        raise HTTPException(status_code=400, detail="Invalid outreach_channel value")
    if contact_person and contact_person not in V12_CONTACT_PERSONS:
        raise HTTPException(status_code=400, detail="Invalid contact_person value")
    if role_category and role_category not in V12_ROLE_CATEGORIES:
        raise HTTPException(status_code=400, detail="Invalid role_category value")
    if follow_up_response and follow_up_response not in V12_FOLLOW_UP_RESPONSES:
        raise HTTPException(status_code=400, detail="Invalid follow_up_response value")
    if follow_up_date:
        follow_up_date = _validate_date(follow_up_date, "Follow-up date")

    ref_code = generate_ref_code()
    
    with get_cursor() as cur:
        # Insert application
        cur.execute(
            """INSERT INTO applications (
                    company_name, person_name, position, date_applied, ref_code, notes,
                    outreach_channel, contact_person, role_category,
                    followed_up, follow_up_date, follow_up_response, rejection_reason
               )
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               RETURNING id""",
            (
                company_name, person_name or None, position, applied_date, ref_code, notes or None,
                outreach_channel or None, contact_person or None, role_category or None,
                bool(followed_up), follow_up_date or None, follow_up_response or None,
                rejection_reason or None
            )
        )
        app_id = cur.fetchone()["id"]
        
        # Insert ref code mapping
        cur.execute(
            """INSERT INTO ref_codes (ref_code, application_id, is_active)
               VALUES (%s, %s, TRUE)""",
            (ref_code, app_id)
        )

    try:
        from routers.intelligence import clear_insights_cache
        clear_insights_cache()
    except Exception:
        pass
    
    ref_link = f"{BASE_URL}/?ref={ref_code}"
    return {
        "id": app_id,
        "company_name": company_name,
        "position": position,
        "ref_code": ref_code,
        "ref_link": ref_link
    }


def _derive_visit_source(referrer_host: str | None, utm_source: str | None, utm_medium: str | None) -> str:
    if utm_medium and "email" in utm_medium.lower():
        return "email_click"
    if (utm_source or "").lower() == "linkedin" or "linkedin." in (referrer_host or ""):
        return "linkedin"
    return "unknown" if referrer_host else "direct"


def log_visit(ref_code: str, request: Request, *, visit_token: str, referrer_host: str | None,
              utm_source: str, utm_medium: str) -> None:
    """
    Keep one visits row per browser session that came from an application link.
    Called by /collect on every send, which keeps time_on_site up to date.
    """
    try:
        with get_cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM visits WHERE ref_code = %s AND NOT is_internal",
                (ref_code,)
            )
            earlier_visits = cur.fetchone()["cnt"]
            visit_source = _derive_visit_source(referrer_host, utm_source, utm_medium)
            cur.execute(
                """INSERT INTO visits (
                        ref_code, visit_count, visit_token, is_return_visit,
                        visit_source, utm_source, utm_medium
                   )
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (visit_token) DO NOTHING
                   RETURNING id""",
                (
                    ref_code, earlier_visits + 1, visit_token, earlier_visits > 0,
                    visit_source, _clean(utm_source, 100) or None, _clean(utm_medium, 100) or None
                )
            )
            is_new = cur.fetchone() is not None
            cur.execute(
                """UPDATE visits SET time_on_site =
                       (SELECT SUM(active_seconds) FROM page_views WHERE session_id = %s)
                   WHERE visit_token = %s""",
                (visit_token, visit_token)
            )
            if not is_new:
                return
            cur.execute(
                """SELECT a.company_name, a.position
                   FROM applications a JOIN ref_codes rc ON rc.application_id = a.id
                   WHERE rc.ref_code = %s""",
                (ref_code,)
            )
            app = cur.fetchone()

        if earlier_visits == 0:
            _send_first_visit_notification(ref_code)
        from routers.intelligence import clear_insights_cache
        clear_insights_cache()
        if app:
            _fire_ga4_recruiter_visit_event(
                request=request,
                ref_code=ref_code,
                company_name=html.unescape(app["company_name"]),
                position=html.unescape(app["position"]),
                is_return_visit=earlier_visits > 0,
                visit_source=visit_source,
                utm_source=utm_source,
                utm_medium=utm_medium,
            )
    except Exception as e:
        print(f"[Tracking] log_visit error: {e}")


def _send_first_visit_notification(ref_code: str):
    """
    Send email notification when a ref link is opened for the first time.
    Silently fails if email is not configured.
    """
    # Get application details for the notification
    with get_cursor() as cur:
        cur.execute("""
            SELECT a.company_name, a.position 
            FROM applications a 
            JOIN ref_codes rc ON rc.application_id = a.id 
            WHERE rc.ref_code = %s
        """, (ref_code,))
        app = cur.fetchone()
    
    if not app:
        return
    
    company, position = html.unescape(app["company_name"]), html.unescape(app["position"])
    subject = f"🔔 Portfolio Viewed: {company} — {position}"
    body = f"""
    Your portfolio has been viewed!
    
    Company: {company}
    Position: {position}
    Ref Code: {ref_code}
    Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
    
    This is the first time someone from this application opened your portfolio link.
    """
    
    send_owner_email(subject, body)


# ─── API Routes ───

@router.post("/generate-ref")
def generate_ref_endpoint(
    request: Request,
    company_name: str = Form(...),
    position: str = Form(...),
    person_name: str = Form(None),
    notes: str = Form(None),
    date_applied: str = Form(None)
):
    """Generate a ref code for a new application and return the full ref link."""
    if not is_logged_in(request):
        raise HTTPException(status_code=403, detail="Access denied")
    _validate_application_input(company_name, position)
    return save_application(
        _clean(company_name),
        _clean(position),
        _clean(person_name),
        _clean(notes, 500),
        date_applied,
    )


# ─── Admin Routes ───

@router.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request, saved: str = "", jd: str = ""):
    """Private admin page: the application form, and the application just saved."""
    if not is_logged_in(request):
        return templates.TemplateResponse(request, "admin_login.html", {
            "redirect_to": "/admin"
        })
    return templates.TemplateResponse(request, "admin.html", {
        "resume": _current_resume(),
        "resume_saved": "resume_saved" in request.query_params,
        "jd_failed": jd == "failed",
        **(_saved_application(int(saved)) if re.fullmatch(r"[0-9]{1,9}", saved) else {}),
    })


def _saved_application(application_id: int) -> dict:
    """What the page shows about an application after saving it."""
    from services.fit.repository import get_active_context, get_application
    try:
        app = get_application(application_id)
        if not app:
            return {}
        return {
            "result": {
                "id": application_id,
                "company_name": html.unescape(app["company_name"]),
                "position": html.unescape(app["position"]),
                "ref_link": f"{BASE_URL}/?ref={app['ref_code']}",
            },
            "jd_saved": get_active_context(application_id) is not None,
            # Reloading the page must not run the check again.
            "checked": (app["assessment_status"] or "not_run") != "not_run",
        }
    except Exception as e:
        print(f"[Admin] Couldn't load the saved application: {type(e).__name__}: {e}")
        return {"saved_not_shown": True}


def _current_resume() -> dict | None:
    from services.fit.repository import get_current_resume
    try:
        return get_current_resume()
    except Exception as e:
        print(f"[Admin] Couldn't load the resume: {type(e).__name__}: {e}")
        return None


def _check_length(text: str, name: str) -> str:
    text = text.strip()
    if not 20 <= len(text) <= MAX_CONTEXT_CHARS:
        raise HTTPException(status_code=400, detail=f"{name} must be 20 to {MAX_CONTEXT_CHARS:,} characters")
    return text


@router.get("/admin/resume", response_class=HTMLResponse)
def resume_page(request: Request):
    """The resume that new applications are checked against."""
    if not is_logged_in(request):
        return templates.TemplateResponse(request, "admin_login.html", {"redirect_to": "/admin/resume"})
    return templates.TemplateResponse(request, "resume.html", {
        "resume": _current_resume(),
    })


@router.post("/admin/resume")
def save_resume_text(request: Request, resume_text: str = Form(...), file_name: str = Form("")):
    if not is_logged_in(request):
        raise HTTPException(status_code=403, detail="Access denied")
    from services.fit.repository import save_resume
    try:
        save_resume(_check_length(resume_text, "Resume"), _clean(file_name) or None)
    except Exception as e:
        print(f"[Admin] Couldn't save the resume: {type(e).__name__}: {e}")
        return templates.TemplateResponse(request, "resume.html", {
            "resume": _current_resume(),
            "error": e.detail if isinstance(e, HTTPException) else "The resume couldn't be saved. Try again.",
        }, status_code=e.status_code if isinstance(e, HTTPException) else 500)
    return RedirectResponse(url="/admin?resume_saved=1", status_code=303)


@router.post("/admin/login")
def admin_login(
    request: Request, 
    password: str = Form(..., max_length=200),
    redirect_to: str = Form("/admin")
):
    """Verify admin password and redirect to the requested page."""
    # Only ever continue to this site's own private pages.
    if not LOGIN_REDIRECTS.fullmatch(redirect_to):
        redirect_to = "/admin"

    attempt_id, blocked = start_login(request)
    error, status = None, 200
    if blocked:
        error, status = f"Too many attempts. Wait {LOGIN_WINDOW_MINUTES} minutes and try again.", 429
    elif not security.PASSWORD_HASH:
        error, status = "Login is off until DASHBOARD_PASSWORD_HASH is set on the server.", 503
    elif not check_password(password):
        error, status = "Incorrect password", 401
    if error:
        return templates.TemplateResponse(request, "admin_login.html", {
            "error": error,
            "redirect_to": redirect_to
        }, status_code=status)

    finish_login(request, attempt_id)
    response = RedirectResponse(url=redirect_to, status_code=303)
    set_session_cookie(response, request)
    set_owner_cookie(response, request)
    from routers.analytics import mark_past_visits_internal
    mark_past_visits_internal(request)
    return response


@router.post("/admin/logout")
def admin_logout():
    response = RedirectResponse(url="/", status_code=303)
    response.delete_cookie("auth")
    return response


@router.get("/admin/panel", response_class=HTMLResponse)
async def admin_panel(request: Request):
    """Legacy admin panel route — redirects to /admin."""
    return RedirectResponse(url="/admin", status_code=303)


@router.post("/admin/application")
def submit_application(
    request: Request,
    company_name: str = Form(""),
    position: str = Form(""),
    person_name: str = Form(""),
    date_applied: str = Form(""),
    outreach_channel: str = Form(""),
    contact_person: str = Form(""),
    role_category: str = Form(""),
    jd_text: str = Form(""),
):
    """Save a new application with its job description, then go to a page that shows its link."""
    if not is_logged_in(request):
        raise HTTPException(status_code=403, detail="Access denied")

    typed = {
        "company_name": company_name, "position": position, "person_name": person_name,
        "date_applied": date_applied, "outreach_channel": outreach_channel,
        "contact_person": contact_person, "role_category": role_category, "jd_text": jd_text,
    }
    # A contact typed before switching to, say, a job portal isn't kept.
    if outreach_channel not in CONTACT_CHANNELS:
        person_name = contact_person = ""
    contact_person = CONTACT_ROLE_BY_CHANNEL.get(outreach_channel, contact_person)

    resume = _current_resume()
    try:
        _validate_application_input(company_name, position)
        jd = _check_length(jd_text, "Job description") if jd_text.strip() else None
        result = save_application(
            _clean(company_name),
            _clean(position),
            _clean(person_name) or None,
            None,
            date_applied or None,
            outreach_channel=outreach_channel or None,
            contact_person=contact_person or None,
            role_category=role_category or None,
        )
    except Exception as e:
        print(f"[Admin] Failed to save application: {type(e).__name__}: {e}")
        # Give back what was typed, so a long job description isn't lost.
        return templates.TemplateResponse(request, "admin.html", {
            "resume": resume,
            "typed": typed,
            "error": e.detail if isinstance(e, HTTPException) else "Something went wrong. Try again.",
        })

    page = f"/admin?saved={result['id']}"
    if jd:
        # The application and its link are already safe, whatever happens here.
        from services.fit.repository import upsert_context
        try:
            upsert_context(result["id"], jd, resume["resume_text"] if resume else None)
        except Exception as e:
            print(f"[Admin] Failed to save job description: {type(e).__name__}: {e}")
            page += "&jd=failed"
    # A redirect, so reloading or going back can't save the application twice.
    return RedirectResponse(url=page, status_code=303)


# ─── Dashboard Routes ───

def load_applications() -> tuple[list[dict], str | None]:
    """Every application with its visits and resume fit, and an error message if loading failed."""
    today = datetime.now().date()
    raw_rows: list[dict] = []
    internal_error: str | None = None
    try:
        from services.fit.repository import get_dashboard_fit_summary
        raw_rows = get_dashboard_fit_summary()
    except Exception as e:
        internal_error = f"{type(e).__name__}: {str(e)[:160]}"
        raw_rows = []

    all_applications: list[dict] = []
    for row in raw_rows:
        first_viewed = None
        fv = row.get("first_visit")
        if fv:
            first_viewed = fv.astimezone(timezone.utc).isoformat()

        date_applied_val = row.get("date_applied")
        date_applied_str = ""
        if date_applied_val:
            try:
                date_applied_str = date_applied_val.strftime("%Y-%m-%d")
            except Exception:
                date_applied_str = str(date_applied_val)

        views = int(row.get("visit_count") or 0)
        outcome = row.get("outcome") or "pending"
        followed_up = bool(row.get("followed_up") or False)

        status = (row.get("assessment_status") or "not_run").strip().lower()
        fit_confidence = row.get("fit_confidence")
        if fit_confidence:
            fit_confidence = str(fit_confidence).strip().lower()

        priority = None
        disagreement = None
        if status in {"completed", "weak_jd"} and fit_confidence in {"high", "medium", "low"}:
            if fit_confidence == "high":
                if views > 0 and not followed_up and date_applied_val and date_applied_val <= (today - timedelta(days=3)):
                    priority = "high"
                else:
                    priority = "medium"
            elif fit_confidence == "medium":
                priority = "medium"
            elif fit_confidence == "low":
                priority = "low"

            disagreement = (fit_confidence == "high" and outcome in {"rejected", "no_response"}) or (fit_confidence == "low" and outcome == "got_call")

        has_context = row.get("context_id") is not None
        if status not in {"completed", "weak_jd"}:
            fit_confidence = ""

        confidence_score = row.get("confidence_score") if status in {"completed", "weak_jd"} else None
        total_score = None
        if isinstance(confidence_score, (int, float)):
            try:
                total_score = int(round(float(confidence_score) * 100))
            except Exception:
                total_score = None

        all_applications.append({
            "id": str(row.get("id")),
            "company_name": html.unescape(row.get("company_name") or ""),
            "person_name": html.unescape(row.get("person_name") or ""),
            "position": html.unescape(row.get("position") or ""),
            "date_applied": date_applied_str,
            "outcome": outcome,
            "ref_code": row.get("ref_code") or "",
            "views": views,
            "first_viewed": first_viewed,
            "viewed": views > 0,
            "followed_up": followed_up,
            "assessment_status": status,
            "has_active_context": has_context,
            "fit_confidence": fit_confidence or "",
            "total_score": total_score,
            "confidence_score": confidence_score,
            "failure_reason": row.get("failure_reason") or "",
            "priority": priority,
            "disagreement": disagreement,
        })
    return all_applications, internal_error


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard_page(request: Request):
    """Private dashboard: who to follow up with, and every application."""
    if not is_logged_in(request):
        return templates.TemplateResponse(request, "admin_login.html", {
            "redirect_to": "/dashboard"
        })

    applications, load_error = load_applications()
    return templates.TemplateResponse(request, "dashboard.html", {
        "applications": applications,
        "error": request.query_params.get("error") or load_error,
    })


@router.post("/dashboard/update-outcome")
async def update_outcome(
    request: Request,
    application_id: int = Form(...),
    outcome: str = Form(...)
):
    """Update application outcome from the dashboard."""
    if not is_logged_in(request):
        raise HTTPException(status_code=403, detail="Access denied")
    
    valid_outcomes = ['pending', 'got_call', 'rejected', 'no_response']
    if outcome not in valid_outcomes:
        raise HTTPException(status_code=400, detail=f"Invalid outcome. Must be one of: {valid_outcomes}")

    try:
        with get_cursor() as cur:
            try:
                cur.execute(
                    """
                    UPDATE applications
                    SET outcome = %s,
                        outcome_date = CASE WHEN %s = 'pending' THEN NULL ELSE CURRENT_DATE END
                    WHERE id = %s
                    RETURNING id
                    """,
                    (outcome, outcome, application_id)
                )
                updated = cur.fetchone()
                if not updated:
                    safe_msg = f"Application not found: id={application_id}"
                    return RedirectResponse(url=f"/dashboard?error={urlparse.quote(safe_msg)}", status_code=303)
            except Exception as e:
                msg = str(e)
                if "outcome_date" in msg and ("does not exist" in msg or "undefined" in msg.lower()):
                    cur.execute(
                        "UPDATE applications SET outcome = %s WHERE id = %s RETURNING id",
                        (outcome, application_id)
                    )
                    updated = cur.fetchone()
                    if not updated:
                        safe_msg = f"Application not found: id={application_id}"
                        return RedirectResponse(url=f"/dashboard?error={urlparse.quote(safe_msg)}", status_code=303)
                else:
                    raise
    except Exception as e:
        print(f"[Dashboard] Failed to update outcome: {type(e).__name__}: {e}")
        safe_msg = f"{type(e).__name__}: {str(e)[:120]}"
        return RedirectResponse(url=f"/dashboard?error={urlparse.quote(safe_msg)}", status_code=303)

    try:
        from routers.intelligence import clear_insights_cache
        clear_insights_cache()
    except Exception:
        pass
    
    return RedirectResponse(url="/dashboard", status_code=303)


@router.get("/admin/context/{application_id}", response_class=HTMLResponse)
async def context_page(request: Request, application_id: int):
    if not is_logged_in(request):
        return templates.TemplateResponse(request, "admin_login.html", {
            "redirect_to": f"/admin/context/{application_id}"
        })

    error = request.query_params.get("error")
    success = request.query_params.get("success")

    try:
        from services.fit.repository import get_application, get_active_context, get_assessment_history
        app = get_application(application_id)
        if not app:
            return templates.TemplateResponse(request, "context.html", {
                "app": {"id": application_id, "company_name": "Unknown", "position": "", "date_applied": "", "outcome": ""},
                "context": None,
                "history": [],
                "latest": None,
                "error": "Application not found",
                "success": None,
            })

        context = get_active_context(application_id)
        history = get_assessment_history(application_id, limit=10)

        for row in history:
            raw = row.get("raw_assessment")
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except Exception:
                    raw = {}
            if not isinstance(raw, dict):
                raw = {}
            row["raw_assessment"] = raw

            total_score = raw.get("total_score")
            if isinstance(total_score, int):
                row["total_score"] = total_score
            else:
                conf = row.get("confidence_score")
                if isinstance(conf, (int, float)):
                    row["total_score"] = int(round(float(conf) * 100))
                else:
                    row["total_score"] = None

            rec = raw.get("recommendation")
            if isinstance(rec, str) and rec.strip():
                row["recommendation"] = rec.strip()
            else:
                fit_score = row.get("fit_score")
                row["recommendation"] = fit_score.strip() if isinstance(fit_score, str) else ""

        latest = None
        current_context_id = context.get("id") if context else None
        current_history = [
            row for row in history
            if current_context_id is not None and row.get("context_id") == current_context_id
        ]
        if current_history:
            app_status = (app.get("assessment_status") or "not_run").strip().lower()
            current_latest = current_history[0]
            latest = {
                "created_at": current_latest.get("created_at"),
                "status": app_status,
                "failure_reason": current_latest.get("failure_reason") if app_status == "failed" else None,
                "total_score": current_latest.get("total_score") if app_status == "completed" else None,
                "recommendation": current_latest.get("recommendation") if app_status == "completed" else None,
                "assessment": current_latest.get("raw_assessment") if app_status == "completed" else None,
            }

        app_view = dict(app)
        for field in ("company_name", "position"):
            app_view[field] = html.unescape(app_view[field])
        if app_view.get("date_applied"):
            app_view["date_applied"] = app_view["date_applied"].strftime("%Y-%m-%d")

        return templates.TemplateResponse(request, "context.html", {
            "app": app_view,
            "context": context,
            "resume_text": (context or {}).get("resume_text") or (_current_resume() or {}).get("resume_text"),
            "history": history,
            "latest": latest,
            "error": error,
            "success": success,
        })
    except Exception as e:
        return templates.TemplateResponse(request, "context.html", {
            "app": {"id": application_id, "company_name": "Unknown", "position": "", "date_applied": "", "outcome": ""},
            "context": None,
            "history": [],
            "latest": None,
            "error": f"{type(e).__name__}: {str(e)[:160]}",
            "success": None,
        })


@router.post("/admin/context/{application_id}")
async def save_context(
    request: Request,
    application_id: int,
    jd_text: str = Form(...),
    resume_text: str = Form(...),
):
    if not is_logged_in(request):
        raise HTTPException(status_code=403, detail="Access denied")

    try:
        from services.fit.repository import upsert_context
        upsert_context(application_id, _check_length(jd_text, "Job description"), _check_length(resume_text, "Resume"))
        message = "success=" + urlparse.quote("Saved. You can check the fit now.")
    except HTTPException as e:
        message = "error=" + urlparse.quote(e.detail)
    except Exception as e:
        print(f"[Admin] Failed to save context: {type(e).__name__}: {e}")
        message = "error=" + urlparse.quote("That couldn't be saved. Try again.")
    return RedirectResponse(url=f"/admin/context/{application_id}?{message}", status_code=303)


@router.post("/admin/assess-fit")
def assess_fit(request: Request, application_id: int = Form(...)):
    if not is_logged_in(request):
        raise HTTPException(status_code=403, detail="Access denied")

    status, result = _run_assessment(application_id)
    if not result["ok"]:
        # 400s are written for the owner; anything else is a code or a technical error.
        result["message"] = result["error"] if status == 400 else FIT_FAILURES.get(
            result["error"], "The fit check didn't finish. Try again in a minute.")
    if "text/html" not in request.headers.get("accept", ""):
        return JSONResponse(status_code=status, content=result)
    # The form on the page: go back to it, where the result is shown.
    if result["ok"]:
        message = "success=" + urlparse.quote("Fit check finished. The result is below.")
    else:
        message = "error=" + urlparse.quote(result["message"])
    return RedirectResponse(url=f"/admin/context/{application_id}?{message}", status_code=303)


FIT_FAILURES = {
    "rate_limited": "The free AI limit was reached. Wait a minute, then try again.",
    "no_skills_in_jd": "The job description doesn't name any specific skills to check. Paste the full version.",
}


def _run_assessment(application_id: int) -> tuple[int, dict]:
    """Compare the saved resume and job description. Returns (HTTP status, result)."""
    try:
        from services.fit.repository import (
            get_active_context, get_current_resume, insert_assessment, set_context_resume, update_assessment_status,
        )
        context = get_active_context(application_id)
        if not context:
            return 400, {"ok": False, "error": "Save a job description first"}

        jd_text = (context.get("jd_text") or "").strip()
        if not jd_text:
            return 400, {"ok": False, "error": "Save a job description first"}

        resume_text = (context.get("resume_text") or "").strip()
        if not resume_text:
            # The job description was saved before there was a resume.
            resume_text = (get_current_resume() or {}).get("resume_text")
            if not resume_text:
                return 400, {"ok": False, "error": "Save your resume first"}
            set_context_resume(context["id"], resume_text)

        try:
            from services.fit.evaluator import EvaluatorFailedError, EvaluatorInvalidError, evaluate_fit
            assessment = evaluate_fit(jd_text, resume_text)
            total_score = assessment.get("total_score")
            recommendation = assessment.get("recommendation")
            assessment_id = insert_assessment(
                application_id,
                context["id"],
                int(total_score),
                str(recommendation or ""),
                assessment,
                None,
            )
            update_assessment_status(application_id, "completed")
            return 200, {"ok": True, "assessment_id": assessment_id, "assessment": assessment}
        except (EvaluatorInvalidError, EvaluatorFailedError) as e:
            failure_reason = str(e) if str(e) else "api_error"
        except Exception:
            failure_reason = "api_error"

        assessment_id = insert_assessment(
            application_id,
            context["id"],
            0,
            "",
            {"error": failure_reason},
            failure_reason,
        )
        update_assessment_status(application_id, "failed")
        return 500, {"ok": False, "assessment_id": assessment_id, "error": failure_reason}
    except Exception as e:
        safe_msg = f"{type(e).__name__}: {str(e)[:160]}"
        return 500, {"ok": False, "error": safe_msg}


@router.post("/dashboard/update-follow-up")
async def update_follow_up(
    request: Request,
    application_id: int = Form(...),
    followed_up: str = Form("true")
):
    """Update follow-up status from the dashboard."""
    if not is_logged_in(request):
        raise HTTPException(status_code=403, detail="Access denied")

    followed_up_bool = str(followed_up).lower() in {"true", "on", "1", "yes"}

    try:
        with get_cursor() as cur:
            cur.execute(
                """
                UPDATE applications
                SET followed_up = %s,
                    follow_up_date = CASE
                        WHEN %s THEN COALESCE(follow_up_date, CURRENT_DATE)
                        ELSE NULL
                    END
                WHERE id = %s
                RETURNING id
                """,
                (followed_up_bool, followed_up_bool, application_id)
            )
            updated = cur.fetchone()
            if not updated:
                safe_msg = f"Application not found: id={application_id}"
                return RedirectResponse(url=f"/dashboard?error={urlparse.quote(safe_msg)}", status_code=303)
    except Exception as e:
        print(f"[Dashboard] Failed to update follow-up: {type(e).__name__}: {e}")
        safe_msg = f"{type(e).__name__}: {str(e)[:120]}"
        return RedirectResponse(url=f"/dashboard?error={urlparse.quote(safe_msg)}", status_code=303)

    try:
        from routers.intelligence import clear_insights_cache
        clear_insights_cache()
    except Exception:
        pass

    return RedirectResponse(url="/dashboard", status_code=303)
