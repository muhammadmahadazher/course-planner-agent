"""FastAPI web server for Course Planner AI Agent (REST + SSE + Google OAuth2 + Secure OAuth Relay + Live Analytics)."""

from __future__ import annotations

import asyncio
import json
import queue
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from agent_core import CoursePlannerAgent
from services.calendar_service import CalendarManager
from services.config import AppConfig, config as default_config
from services.demos_generator import ensure_all_demo_files, generate_1min_demo_pdf
from services.documents import FileRegistry, inspect_uploaded_file
from services.models import AgentRunRequest
from services.scheduler import get_zone

APP_VERSION = "1.2.0"
STATIC_DIR = Path(__file__).resolve().parent / "static"
SESSION_COOKIE_NAME = "cp_uid"


def _public_url_for(request: Request, route_name: str) -> str:
    """Resolve public callback URL, respecting X-Forwarded-Proto on HTTPS reverse proxies."""
    url = str(request.url_for(route_name))
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if url.startswith("http://") and (forwarded_proto == "https" or ".hf.space" in url or ".onrender.com" in url):
        url = "https://" + url[len("http://") :]
    return url


def _public_authorization_response_url(request: Request) -> str:
    """Resolve current callback URL with https scheme when behind an HTTPS reverse proxy."""
    url = str(request.url)
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if url.startswith("http://") and (forwarded_proto == "https" or ".hf.space" in url or ".onrender.com" in url):
        url = "https://" + url[len("http://") :]
    return url


def create_app(app_config: AppConfig | None = None) -> FastAPI:
    """Application factory so tests, local desktop, and hosted Render deployments share identical wiring."""
    cfg = app_config or default_config
    cfg.ensure_directories()
    ensure_all_demo_files(cfg, force=False)

    file_registry = FileRegistry(cfg)
    root_calendar_manager = CalendarManager(cfg)
    user_calendars: dict[str, CalendarManager] = {}
    agent = CoursePlannerAgent(
        file_registry=file_registry,
        calendar_manager=root_calendar_manager,
        app_config=cfg,
    )

    app = FastAPI(
        title="Course Planner AI Agent",
        version=APP_VERSION,
        description="Autonomous multi-tool Gemini AI Agent for semester course planning & Google Calendar automation.",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def attach_session_cookie(request: Request, call_next):
        uid = request.cookies.get(SESSION_COOKIE_NAME)
        created_uid = False
        if not uid or not uid.replace("-", "").replace("_", "").isalnum() or len(uid) > 48:
            uid = uuid.uuid4().hex
            created_uid = True
        request.state.user_key = uid
        response = await call_next(request)
        if created_uid:
            is_https = (
                (request.headers.get("x-forwarded-proto") or "").lower().startswith("https")
                or request.url.scheme == "https"
                or ".hf.space" in str(request.url)
            )
            response.set_cookie(
                key=SESSION_COOKIE_NAME,
                value=uid,
                httponly=True,
                samesite="none" if is_https else "lax",
                secure=is_https,
                max_age=60 * 60 * 24 * 30,
            )
        return response

    def get_user_calendar(request: Request) -> CalendarManager:
        if not cfg.multi_user_sessions:
            return root_calendar_manager
        uid = getattr(request.state, "user_key", None) or request.cookies.get(SESSION_COOKIE_NAME) or "anon"
        mgr = user_calendars.get(uid)
        if mgr is None:
            mgr = CalendarManager(cfg, user_key=uid)
            user_calendars[uid] = mgr
        return mgr

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    app.state.cfg = cfg
    app.state.file_registry = file_registry
    app.state.calendar_manager = root_calendar_manager
    app.state.agent = agent

    # frontend root, health, and live analytics

    @app.get("/", response_class=HTMLResponse)
    def serve_index():
        index_file = STATIC_DIR / "index.html"
        if not index_file.exists():
            return HTMLResponse("<h1>Course Planner AI Agent API is running</h1>")
        return FileResponse(str(index_file), headers={"Cache-Control": "no-store"})

    @app.get("/api/health")
    def health(request: Request):
        cal = get_user_calendar(request)
        return {
            "ok": True,
            "version": APP_VERSION,
            "hosted_mode": cfg.multi_user_sessions,
            "oauth_relay_configured": bool(cfg.oauth_relay_url),
            "has_env_api_key": bool(cfg.gemini_api_key),
            "default_model": cfg.gemini_model,
            "calendar": cal.get_status("auto"),
            "analytics": agent.get_analytics_snapshot(),
        }

    @app.get("/api/analytics")
    def get_analytics():
        return {"ok": True, "session": agent.get_analytics_snapshot()}

    @app.post("/api/analytics/reset")
    def reset_analytics():
        return {"ok": True, "session": agent.reset_analytics()}

    # file upload and demo loader routes

    @app.post("/api/files/upload")
    async def upload_file(file: UploadFile = File(...)):
        content = await file.read()
        if len(content) > cfg.max_upload_bytes:
            max_mb = cfg.max_upload_bytes // (1024 * 1024)
            raise HTTPException(status_code=413, detail=f"File exceeds the {max_mb} MB upload limit.")
        record = file_registry.register_bytes(file.filename or "upload", content)
        preview_check = inspect_uploaded_file(file_registry, record.file_id)
        return {"ok": True, "file": record.model_dump(), "preflight_check": preview_check}

    @app.get("/api/demos")
    def list_demos():
        ensure_all_demo_files(cfg, force=False)
        items = [
            {
                "id": "demo_course_plan_1min.pdf",
                "label": "1-Minute Course Plan: CS-401 (PDF)",
                "category": "valid_demo",
                "description": "Raw CS-401 syllabus compressed into 60 seconds (no AI hints inside).",
            },
            {
                "id": "demo_course_plan_1min.docx",
                "label": "1-Minute Course Plan: SE-305 (Word .docx)",
                "category": "valid_demo",
                "description": "Raw SE-305 Word syllabus compressed into 60 seconds; tests Word-to-PDF conversion.",
            },
            {
                "id": "demo_full_semester_syllabus.pdf",
                "label": "Full 14-Week Semester: CS-310 (PDF)",
                "category": "valid_demo",
                "description": "Realistic 14-week Machine Learning syllabus.",
            },
            {
                "id": "demo_full_semester_course2.docx",
                "label": "Full 14-Week Semester: DS-220 (Word .docx)",
                "category": "valid_demo",
                "description": "Overlapping 14-week Database Systems syllabus for multi-course semester planning.",
            },
            {
                "id": "invalid_not_a_course_plan.pdf",
                "label": "Edge Case: Non-Syllabus PDF (Cafe Receipt)",
                "category": "edge_case",
                "description": "Valid PDF containing a cafe receipt & recipe — agent must refuse to pollute your calendar.",
            },
            {
                "id": "fake_spoofed_extension.pdf",
                "label": "Edge Case: Spoofed .pdf (Renamed .txt)",
                "category": "edge_case",
                "description": "Plain text renamed to .pdf — tests binary magic-byte (%PDF-) security check.",
            },
            {
                "id": "unsupported_notes.txt",
                "label": "Edge Case: Unsupported Format (.txt)",
                "category": "edge_case",
                "description": "Unsupported file type — agent must refuse cleanly and explain accepted formats.",
            },
        ]
        return {"ok": True, "demos": items}

    @app.post("/api/demos/load/{demo_name}")
    def load_demo_file(request: Request, demo_name: str, refresh_live_timestamps: bool = False):
        allowed = {
            "demo_course_plan_1min.pdf",
            "demo_course_plan_1min.docx",
            "demo_full_semester_syllabus.pdf",
            "demo_full_semester_course2.docx",
            "invalid_not_a_course_plan.pdf",
            "fake_spoofed_extension.pdf",
            "unsupported_notes.txt",
        }
        if demo_name not in allowed:
            raise HTTPException(status_code=404, detail=f"Unknown demo file '{demo_name}'.")

        ensure_all_demo_files(cfg, force=False)
        demo_path = cfg.demos_dir / demo_name

        if demo_name == "demo_course_plan_1min.pdf" and refresh_live_timestamps:
            cal = get_user_calendar(request)
            status = cal.get_status("auto")
            tz = get_zone(status["timezone"])
            anchor = (datetime.now(tz).replace(microsecond=0) + timedelta(minutes=2)).replace(second=0)
            if (anchor - datetime.now(tz)).total_seconds() < 95:
                anchor += timedelta(minutes=1)
            generate_1min_demo_pdf(demo_path, anchor_start=anchor)

        record = file_registry.register_existing_file(demo_path, display_name=demo_name, copy_to_uploads=True)
        preview = inspect_uploaded_file(file_registry, record.file_id)
        return {
            "ok": True,
            "file": record.model_dump(),
            "preflight_check": preview,
            "is_1min_demo": "1min" in demo_name,
        }

    @app.get("/api/files/{file_id}/download")
    def download_registered_file(file_id: str):
        record = file_registry.get(file_id)
        if not record or not Path(record.stored_path).exists():
            raise HTTPException(status_code=404, detail="File not found.")
        return FileResponse(record.stored_path, filename=record.original_filename)

    @app.get("/api/exports/{filename}")
    def download_ics_export(filename: str):
        safe_name = Path(filename).name
        target = cfg.exports_dir / safe_name
        if not target.exists():
            raise HTTPException(status_code=404, detail="Export file not found.")
        return FileResponse(str(target), filename=safe_name, media_type="text/calendar")

    # google calendar oauth (direct, local relay client, sign out)

    @app.get("/api/calendar/status")
    def get_calendar_status(request: Request, mode: str = "auto"):
        return get_user_calendar(request).get_status(mode)

    @app.get("/api/calendar/events")
    def list_calendar_events(request: Request, mode: str = "auto", days_ahead: int = 180):
        cal = get_user_calendar(request)
        status = cal.get_status(mode)
        tz = get_zone(status["timezone"])
        now = datetime.now(tz)
        start = (now - timedelta(hours=12)).isoformat()
        end = (now + timedelta(days=max(1, min(days_ahead, 400)))).isoformat()
        return cal.list_events(start_iso=start, end_iso=end, requested_mode=mode)

    @app.post("/api/calendar/credentials")
    async def upload_google_credentials(file: UploadFile = File(...)):
        raw = await file.read()
        try:
            return root_calendar_manager.save_credentials_json(raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/auth/google/start")
    def google_auth_start(request: Request):
        cal = get_user_calendar(request)
        if cal.has_local_google_oauth():
            redirect_uri = _public_url_for(request, "google_auth_callback")
            res = cal.start_google_oauth(redirect_uri=redirect_uri)
        elif cal.has_oauth_relay():
            local_cb = _public_url_for(request, "google_relay_client_callback")
            res = cal.start_relay_client_oauth(local_callback_uri=local_cb)
        else:
            redirect_uri = _public_url_for(request, "google_auth_callback")
            return HTMLResponse(
                f"""<!DOCTYPE html><html><body style='font-family:system-ui,sans-serif;max-width:620px;margin:3rem auto;padding:1.5rem;background:#f8fafc;color:#0f172a'>
                <div style='background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:1.5rem'>
                  <h2 style='margin-top:0'>One-Time Google Calendar OAuth Setup</h2>
                  <p style='color:#475569'>To enable 1-click Google Sign-In on this copy, either set <code>OAUTH_RELAY_URL</code> in <code>.env</code> (pointing to a hosted deployment) OR configure your own Google Cloud OAuth Client ID once:</p>
                  <ol style='line-height:1.7;color:#334155'>
                    <li>Enable <strong>Google Calendar API</strong> in <a href='https://console.cloud.google.com/apis/library/calendar-json.googleapis.com' target='_blank'>Google Cloud Console</a>.</li>
                    <li>Under <strong>OAuth consent screen</strong> (External), publish app or add your Gmail as a Test User.</li>
                    <li>Under <strong>Credentials &rarr; Create OAuth client ID &rarr; Web application</strong>, add Redirect URI:<br/>
                        <code style='background:#f1f5f9;padding:2px 6px;border-radius:4px'>{redirect_uri}</code></li>
                    <li>Save the JSON in the project root (or set <code>GOOGLE_CLIENT_ID</code> &amp; <code>GOOGLE_CLIENT_SECRET</code> in <code>.env</code>), then restart.</li>
                  </ol>
                  <p style='margin-top:1.2rem'><a href='/' style='background:#2563eb;color:#fff;padding:8px 14px;border-radius:6px;text-decoration:none;font-weight:600'>&larr; Back to Course Planner AI</a></p>
                </div></body></html>""",
                status_code=400,
            )

        if not res.get("ok"):
            return HTMLResponse(
                f"<html><body style='font-family:sans-serif;padding:2rem;background:#f8fafc;color:#0f172a'>"
                f"<h2>Google Calendar Sign-In Error</h2><p>{res.get('error')}</p>"
                f"<p><a href='/' style='color:#2563eb'>Return to Course Planner AI</a></p></body></html>",
                status_code=400,
            )
        return RedirectResponse(url=res["auth_url"])

    @app.get("/auth/google/callback", name="google_auth_callback")
    def google_auth_callback(request: Request, state: str = "", error: str = ""):
        if error:
            return HTMLResponse(
                f"<html><body style='font-family:sans-serif;padding:2rem;background:#f8fafc;color:#0f172a'>"
                f"<h2>Google Sign-In Cancelled</h2><p>Error: {error}</p>"
                f"<p><a href='/' style='color:#2563eb'>Return to Course Planner AI</a></p></body></html>"
            )
        cal = get_user_calendar(request)
        res = cal.finish_google_oauth(state=state, authorization_response_url=_public_authorization_response_url(request))
        if not res.get("ok"):
            return HTMLResponse(
                f"<html><body style='font-family:sans-serif;padding:2rem;background:#f8fafc;color:#0f172a'>"
                f"<h2>Google Calendar Connection Failed</h2><p>{res.get('error')}</p>"
                f"<p><a href='/' style='color:#2563eb'>Return to Course Planner AI</a></p></body></html>",
                status_code=400,
            )
        return RedirectResponse(url="/?google_connected=1")

    @app.get("/auth/google/relay-callback", name="google_relay_client_callback")
    def google_relay_client_callback(request: Request, exchange_code: str = "", nonce: str = "", error: str = ""):
        """Local desktop client callback receiving a short-lived one-time exchange_code from hosted relay."""
        if error:
            return HTMLResponse(
                f"<html><body style='font-family:sans-serif;padding:2rem;background:#f8fafc;color:#0f172a'>"
                f"<h2>Google Sign-In Cancelled</h2><p>{error}</p>"
                f"<p><a href='/' style='color:#2563eb'>Return to Course Planner AI</a></p></body></html>"
            )
        cal = get_user_calendar(request)
        res = cal.finish_relay_client_oauth(exchange_code=exchange_code, nonce=nonce)
        if not res.get("ok"):
            return HTMLResponse(
                f"<html><body style='font-family:sans-serif;padding:2rem;background:#f8fafc;color:#0f172a'>"
                f"<h2>Google Sign-In Failed</h2><p>{res.get('error')}</p>"
                f"<p><a href='/' style='color:#2563eb'>Return to Course Planner AI</a></p></body></html>",
                status_code=400,
            )
        return RedirectResponse(url="/?google_connected=1")

    # hosted oauth relay routes (loopback callbacks only)

    @app.get("/oauth/relay/start")
    def oauth_relay_start(request: Request, local_callback: str = "", nonce: str = ""):
        relay_cb = _public_url_for(request, "oauth_relay_server_callback")
        res = root_calendar_manager.start_relay_server_oauth(
            relay_callback_uri=relay_cb,
            local_callback=local_callback,
            nonce=nonce,
        )
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error", "Invalid relay request."))
        return RedirectResponse(url=res["auth_url"])

    @app.get("/oauth/relay/callback", name="oauth_relay_server_callback")
    def oauth_relay_callback(request: Request, state: str = "", error: str = ""):
        if error:
            return HTMLResponse(
                f"<html><body style='font-family:sans-serif;padding:2rem'>"
                f"<h2>Google Sign-In Cancelled</h2><p>{error}</p></body></html>",
                status_code=400,
            )
        res = root_calendar_manager.finish_relay_server_oauth(
            state=state,
            authorization_response_url=_public_authorization_response_url(request),
        )
        if not res.get("ok"):
            return HTMLResponse(
                f"<html><body style='font-family:sans-serif;padding:2rem'>"
                f"<h2>OAuth Relay Error</h2><p>{res.get('error')}</p></body></html>",
                status_code=400,
            )
        return RedirectResponse(url=res["redirect_url"])

    @app.post("/oauth/relay/exchange")
    def oauth_relay_exchange(payload: dict[str, Any] = Body(...)):
        code = str(payload.get("exchange_code") or "")
        res = root_calendar_manager.consume_relay_exchange_code(code)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error", "Invalid exchange code."))
        return res

    @app.post("/oauth/relay/refresh")
    def oauth_relay_refresh(payload: dict[str, Any] = Body(...)):
        refresh_token = str(payload.get("refresh_token") or "")
        res = root_calendar_manager.refresh_token_via_server(refresh_token)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error", "Token refresh failed."))
        return res

    @app.post("/auth/google/signout")
    @app.post("/api/calendar/disconnect")
    def signout_google_calendar(request: Request):
        return get_user_calendar(request).disconnect_google()

    @app.post("/api/calendar/clear-agent-events")
    def clear_agent_events(request: Request, mode: str = "auto", course_code: str | None = None):
        return get_user_calendar(request).clear_agent_events(course_code=course_code, requested_mode=mode)

    @app.post("/api/calendar/sandbox/reset")
    def reset_sandbox(request: Request, seed_busy: bool = True):
        return get_user_calendar(request).reset_sandbox(seed_demo_busy_slots=seed_busy)

    @app.post("/api/calendar/sandbox/inject-conflict")
    def inject_sandbox_conflict(request: Request):
        return get_user_calendar(request).add_sandbox_busy_conflict(minutes_from_now=2, duration_seconds=20)

    # agent run endpoints (sync json and live sse stream)

    @app.post("/api/agent/run")
    def run_agent_sync(request: Request, payload: AgentRunRequest):
        cal = get_user_calendar(request)
        result = agent.run(
            user_message=payload.user_message,
            file_id=payload.file_id,
            file_ids=payload.file_ids,
            session_id=payload.session_id,
            api_key=payload.gemini_api_key,
            model=payload.model,
            study_preferences=payload.study_preferences,
            calendar_mode=payload.calendar_mode,
            test_1min_mode=payload.test_1min_mode,
            calendar_manager_override=cal,
        )
        return JSONResponse(result)

    @app.post("/api/agent/stream")
    async def run_agent_stream(request: Request, payload: AgentRunRequest):
        """Stream every Thought -> Tool Call -> Tool Result + Live Analytics via SSE."""
        cal = get_user_calendar(request)
        event_queue: queue.Queue[tuple[str, Any] | None] = queue.Queue()

        def worker():
            try:
                result = agent.run(
                    user_message=payload.user_message,
                    file_id=payload.file_id,
                    file_ids=payload.file_ids,
                    session_id=payload.session_id,
                    api_key=payload.gemini_api_key,
                    model=payload.model,
                    study_preferences=payload.study_preferences,
                    calendar_mode=payload.calendar_mode,
                    test_1min_mode=payload.test_1min_mode,
                    on_event=lambda ev: event_queue.put(("trace", ev)),
                    calendar_manager_override=cal,
                )
                event_queue.put(("complete", result))
            except Exception as exc:
                event_queue.put(("complete", {"ok": False, "error": str(exc), "final_response": str(exc)}))
            finally:
                event_queue.put(None)

        threading.Thread(target=worker, daemon=True).start()

        async def sse_generator():
            while True:
                try:
                    item = await asyncio.to_thread(event_queue.get, True, 0.25)
                except queue.Empty:
                    yield ": heartbeat\n\n"
                    continue
                if item is None:
                    break
                ev_type, data = item
                yield f"event: {ev_type}\ndata: {json.dumps(data, default=str)}\n\n"

        return StreamingResponse(
            sse_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/api/agent/session/reset")
    def reset_session(session_id: str):
        agent.clear_session(session_id)
        return {"ok": True}

    return app


app = create_app()
