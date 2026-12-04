"""Publish an explicit, revocable snapshot of a finished report."""

from hashlib import sha256
import hmac
from html import escape
import json
import os
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from markdown_it import MarkdownIt
from pydantic import BaseModel, Field
from supabase import Client, create_client
from supabase_auth.errors import AuthApiError

from app.core.logger import logger


router = APIRouter()
bearer = HTTPBearer(auto_error=False)
markdown_renderer = MarkdownIt(options_update={"html": False}).enable("table").disable("image")
MAX_TITLE = 300
MAX_MARKDOWN = 60_000
PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, noarchive",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
}


class ShareRequest(BaseModel):
    proof: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    title: str = Field(default="", max_length=2000)
    markdown: str = Field(default="", max_length=MAX_MARKDOWN)


def share_database() -> Client:
    # Use a separate client from the history routes, which set per-user headers.
    return create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"])


def snapshot(title, markdown):
    if not isinstance(title, str) or not isinstance(markdown, str):
        return None
    title = " ".join(title.split())[:MAX_TITLE]
    if not title or not markdown.strip() or len(markdown) > MAX_MARKDOWN:
        return None
    return {"title": title, "markdown": markdown}


def report_share_proof(report_id: str, report: dict) -> str:
    message = json.dumps([report_id, report["title"], report["markdown"]], ensure_ascii=True)
    secret = os.environ.get("REPORT_SHARE_SIGNING_KEY") or os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    return hmac.new(secret.encode(), b"heysignal:share-proof:v1:" + message.encode(), sha256).hexdigest()


def guest_owner(proof: str) -> str:
    return "guest:" + sha256(proof.encode()).hexdigest()


@router.post("/api/report-sharing/{report_id}/{action}")
def manage_report_share(
    report_id: UUID,
    action: Literal["status", "publish", "revoke"],
    body: ShareRequest,
    response: Response,
    auth: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Client = Depends(share_database),
):
    response.headers["Cache-Control"] = "no-store"
    report_id = str(report_id)
    try:
        if body.proof:
            owner = guest_owner(body.proof)
            if action == "publish":
                report = snapshot(body.title, body.markdown)
                if not report or not hmac.compare_digest(body.proof, report_share_proof(report_id, report)):
                    raise HTTPException(403, "This report could not be verified. Generate a new report to share.")
        elif auth:
            identity = db.auth.get_user(auth.credentials)
            if identity is None or identity.user is None:
                raise HTTPException(401, "Sign in again to manage this link.")
            user = identity.user
            owner = f"account:{user.id}"
            if action == "publish":
                rows = (db.table("user_report_history").select("report_summary")
                        .eq("user_id", user.id).eq("report_summary->>job_id", report_id)
                        .limit(1).execute().data)
                saved = rows[0]["report_summary"] if rows else {}
                report = snapshot(saved.get("refined_topic") or saved.get("topic"),
                                  saved.get("final_report_data", {}).get("editing"))
                if not report:
                    raise HTTPException(404, "This report is unavailable to share.")
        else:
            raise HTTPException(401, "Generate a new report to share from this browser.")

        shares = db.table("shared_reports")
        if action == "revoke":
            shares.delete().eq("report_id", report_id).eq("owner_key", owner).execute()
            return {"id": None}
        if action == "publish":
            shares.upsert(
                {"report_id": report_id, "owner_key": owner, **report},
                on_conflict="report_id,owner_key",
                ignore_duplicates=True,
            ).execute()
        rows = shares.select("id").eq("report_id", report_id).eq("owner_key", owner).limit(1).execute().data
        return {"id": rows[0]["id"] if rows else None}
    except AuthApiError as error:
        if error.status in (400, 401, 403):
            raise HTTPException(401, "Sign in again to manage this link.") from error
        raise HTTPException(503, "Sharing is temporarily unavailable. Try again shortly.") from error
    except HTTPException:
        raise
    except Exception as error:
        logger.warning("Report sharing %s failed (%s)", action, type(error).__name__)
        raise HTTPException(503, "Sharing is temporarily unavailable. Try again shortly.") from error


@router.get("/s/{share_id}", response_class=HTMLResponse)
@router.head("/s/{share_id}", include_in_schema=False)
def read_shared_report(share_id: str, db: Client = Depends(share_database)):
    try:
        share_id = str(UUID(share_id))
    except ValueError:
        return share_page("This link is unavailable", "<p>It may have been turned off.</p>", status=404)
    try:
        rows = db.table("shared_reports").select("title,markdown").eq("id", share_id).limit(1).execute().data
    except Exception as error:
        logger.warning("Shared report lookup failed (%s)", type(error).__name__)
        return share_page("This report couldn’t load", "<p>Try opening the link again shortly.</p>", status=503)
    if not rows:
        return share_page("This link is unavailable", "<p>It may have been turned off.</p>", status=404)
    return share_page(rows[0]["title"], markdown_renderer.render(rows[0]["markdown"]), share_id=share_id)


def share_page(title, article_html, *, share_id=None, status=200):
    site = escape(os.getenv("REPORT_SHARE_SITE_URL", "https://www.heysignal.app").rstrip("/"), quote=True)
    title = escape(title, quote=True)
    meta = ""
    if share_id:
        url = f"{site}/s/{share_id}"
        meta = f"""
<link rel="canonical" href="{url}">
<meta property="og:type" content="article">
<meta property="og:site_name" content="HeySignal">
<meta property="og:title" content="{title}">
<meta property="og:description" content="Read this research report on HeySignal.">
<meta property="og:url" content="{url}">
<meta property="og:image" content="{site}/report-share.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">"""
    return HTMLResponse(f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,noarchive">
<title>{title} · HeySignal</title>{meta}
<style>
  :root {{ color-scheme: light; background: #f8fafc; color: #182133; font: 17px/1.65 system-ui, sans-serif }}
  body {{ margin: 0 }}
  header {{ background: #fff; border-bottom: 1px solid #dde3ee }}
  nav, main {{ max-width: 740px; margin: auto; padding-inline: 24px }}
  nav {{ padding-block: 14px }}
  nav a {{ text-decoration: none; color: #182133; font-weight: 750 }}
  nav span {{ display: inline-block; border-radius: 8px; background: #2456d8; color: white;
    margin-right: 8px; width: 1.65em; text-align: center }}
  main {{ padding-block: clamp(28px, 6vw, 64px); overflow-wrap: anywhere }}
  h1 {{ font-size: clamp(30px, 6vw, 54px); line-height: 1.12; margin: 0 0 24px }}
  article {{ border-top: 1px solid #dde3ee; padding-top: 12px }}
  article h1 {{ font-size: 1.6rem }}
  h2, h3 {{ line-height: 1.3 }}
  a {{ color: #204dbd }}
  blockquote {{ border-left: 3px solid #b4c4ef; margin-inline: 0; padding-left: 16px }}
  pre, table {{ display: block; max-width: 100%; overflow: auto }}
  table {{ border-collapse: collapse }}
  th, td {{ border: 1px solid #dde3ee; padding: 4px 10px }}
  footer {{ margin-top: 30px }}
</style>
</head><body>
<header><nav><a href="{site}/"><span aria-hidden="true">H</span>HeySignal</a></nav></header>
<main><h1>{title}</h1><article>{article_html}</article>
<footer><a href="{site}/#top-search-section">Create a report on HeySignal</a></footer></main>
</body></html>""", status_code=status, headers=PAGE_HEADERS)
