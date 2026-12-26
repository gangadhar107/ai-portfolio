"""
AI-Powered Portfolio — FastAPI Application
v1.0: Portfolio + Ref Code Tracking + SQL Analytics
"""

import os
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from dotenv import load_dotenv
from security import protect
from routers.tracking import router as tracking_router, _is_internal_visit
from routers.intelligence import router as intelligence_router
from routers.analytics import router as analytics_router

load_dotenv()

app = FastAPI(
    title="AI Portfolio",
    description="AI-Powered Portfolio with ref code tracking",
    version="1.0.0",
    # The API reference would list every private route.
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.middleware("http")(protect)

# Include routers
app.include_router(tracking_router)
app.include_router(intelligence_router)
app.include_router(analytics_router)

# Static files (CSS, JS, images)
app.mount("/static", StaticFiles(directory="static"), name="static")

# Jinja2 templates
templates = Jinja2Templates(directory="templates")
templates.env.globals["GA4_MEASUREMENT_ID"] = os.getenv("GA4_MEASUREMENT_ID", "").strip()
templates.env.globals["is_internal_visit"] = _is_internal_visit

# Environment
CALENDLY_LINK = os.getenv("CALENDLY_LINK", "https://calendly.com")


# ─── Public Pages ───

@app.get("/")
async def home(request: Request):
    """Home page."""
    return templates.TemplateResponse(request, "home.html", {
        "active_page": "home"
    })


@app.get("/about")
async def about(request: Request):
    """About page."""
    return templates.TemplateResponse(request, "about.html", {
        "active_page": "about"
    })


@app.get("/projects")
async def projects(request: Request):
    """Projects page."""
    return templates.TemplateResponse(request, "projects_final.html", {
        "active_page": "projects"
    })


@app.get("/projects/insightagent")
async def project_insightagent(request: Request):
    """InsightAgent case study."""
    return templates.TemplateResponse(request, "project_insightagent.html", {
        "active_page": "projects"
    })


@app.get("/projects/portfolio")
async def project_portfolio(request: Request):
    """Case study of this site and its application tracker."""
    return templates.TemplateResponse(request, "project_portfolio.html", {
        "active_page": "projects"
    })


@app.get("/experience/vyapar")
async def experience_vyapar(request: Request):
    """Work done at Vyapar. Keep company figures and unreleased plans off this page."""
    return templates.TemplateResponse(request, "experience_vyapar.html", {
        "active_page": "experience"
    })


@app.get("/blog")
async def blog(request: Request):
    """Blog page — case studies and build logs."""
    return templates.TemplateResponse(request, "blog.html", {
        "active_page": "blog"
    })


@app.get("/contact")
async def contact(request: Request):
    """Contact page with Calendly link."""
    return templates.TemplateResponse(request, "contact.html", {
        "active_page": "contact",
        "calendly_link": CALENDLY_LINK
    })


@app.get("/health")
async def health_check():
    """Health check endpoint for deployment verification."""
    return {"status": "healthy", "version": "1.0.0"}
