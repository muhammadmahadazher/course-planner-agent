"""Google Calendar API v3 OAuth2 integration, Local Calendar Sandbox, and .ics exporter."""

from __future__ import annotations

import json
import os
import secrets
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from services.config import AppConfig, config as default_config, get_system_timezone_name
from services.scheduler import compute_event_fingerprint, get_zone, parse_iso_datetime

# full calendar scope gives primary calendar metadata (email + timezone) + event crud
GOOGLE_SCOPES = ["https://www.googleapis.com/auth/calendar"]

# google calendar official colorid palette for visual clarity
EVENT_TYPE_COLORS: dict[str, str] = {
    "exam": "11",            # Tomato (Red)
    "deadline": "6",         # Tangerine (Orange)
    "assignment": "6",       # Tangerine
    "project": "3",          # Grape (Purple)
    "quiz": "5",             # Banana (Yellow)
    "milestone_check": "10", # Basil (Green)
    "study_session": "9",    # Blueberry (Blue)
    "lecture": "7",          # Peacock (Cyan)
    "other": "8",            # Graphite
}


def _build_reminder_overrides(
    email_minutes: list[int] | None,
    popup_minutes: list[int] | None,
) -> list[dict[str, Any]]:
    """Build valid Google Calendar reminder overrides (guaranteed email reminder, max 5 total)."""
    overrides: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()

    for m in email_minutes or [1440, 60]:
        val = max(0, min(40320, int(m)))
        key = ("email", val)
        if key not in seen:
            seen.add(key)
            overrides.append({"method": "email", "minutes": val})

    # always guarantee at least one email reminder
    if not any(o["method"] == "email" for o in overrides):
        overrides.append({"method": "email", "minutes": 60})

    for m in popup_minutes if popup_minutes is not None else [30]:
        val = max(0, min(40320, int(m)))
        key = ("popup", val)
        if key not in seen:
            seen.add(key)
            overrides.append({"method": "popup", "minutes": val})

    # google calendar api v3 enforces a maximum of 5 overrides per event
    return overrides[:5]


def _normalize_google_event(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a Google Calendar API event object into a uniform schema."""
    start_obj = raw.get("start") or {}
    end_obj = raw.get("end") or {}
    start_iso = start_obj.get("dateTime") or start_obj.get("date") or ""
    end_iso = end_obj.get("dateTime") or end_obj.get("date") or ""
    priv = (raw.get("extendedProperties") or {}).get("private") or {}
    reminders = (raw.get("reminders") or {}).get("overrides") or []
    return {
        "id": raw.get("id", ""),
        "title": raw.get("summary") or "(No Title)",
        "start_iso": start_iso,
        "end_iso": end_iso,
        "description": raw.get("description") or "",
        "html_link": raw.get("htmlLink") or "",
        "event_type": priv.get("event_type", "external"),
        "course_code": priv.get("course_code", ""),
        "source": priv.get("source", "user_existing"),
        "fingerprint": priv.get("fingerprint", ""),
        "color_id": raw.get("colorId", ""),
        "reminders": reminders,
    }


def validate_local_relay_callback(callback_url: str) -> tuple[bool, str]:
    """Strictly allow OAuth relay callbacks ONLY to loopback localhost / 127.0.0.1."""
    if not callback_url or not isinstance(callback_url, str):
        return False, "Missing local_callback URL."
    try:
        parsed = urllib.parse.urlparse(callback_url.strip())
    except Exception:
        return False, "Malformed local_callback URL."
    if parsed.scheme != "http":
        return False, "Relay callback must use http:// on localhost."
    if parsed.hostname not in {"127.0.0.1", "localhost"}:
        return False, "Relay callback host must strictly be 127.0.0.1 or localhost."
    if parsed.path != "/auth/google/relay-callback":
        return False, "Relay callback path must be /auth/google/relay-callback."
    if parsed.query or parsed.fragment:
        return False, "Relay callback must not include query parameters or fragments."
    return True, ""


class CalendarManager:
    """Unified interface for Real Google Calendar (OAuth2 + Secure Relay) and Local Calendar Sandbox."""

    def __init__(self, app_config: AppConfig | None = None, user_key: str | None = None) -> None:
        self.cfg = app_config or default_config
        self.user_key = user_key
        self.cfg.ensure_directories()
        # in-memory oauth flows keyed by state so pkce code_verifier survives redirect
        self._pending_oauth_flows: dict[str, Any] = {}
        # relay server state (hosted render server) & client csrf nonces (local run.bat)
        self._pending_relay_flows: dict[str, dict[str, Any]] = {}
        self._relay_exchange_codes: dict[str, dict[str, Any]] = {}
        self._pending_client_nonces: dict[str, float] = {}
        self._ensure_sandbox_initialized()

    @property
    def _token_file(self) -> Path:
        return self.cfg.session_token_file(self.user_key)

    @property
    def _sandbox_file(self) -> Path:
        return self.cfg.session_sandbox_file(self.user_key)

    # google oauth2 lifecycle (direct and hosted relay)

    def has_local_google_oauth(self) -> bool:
        has_file = self.cfg.credentials_file.exists() and self.cfg.credentials_file.is_file()
        has_env = bool(self.cfg.google_client_id and self.cfg.google_client_secret)
        return has_file or has_env

    def has_oauth_relay(self) -> bool:
        return bool(self.cfg.oauth_relay_url)

    def has_google_credentials_file(self) -> bool:
        return self.has_local_google_oauth() or self.has_oauth_relay()

    def _build_client_config_from_env(self, redirect_uri: str) -> dict[str, Any]:
        return {
            "web": {
                "client_id": self.cfg.google_client_id,
                "client_secret": self.cfg.google_client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": [redirect_uri],
            }
        }

    def save_credentials_json(self, raw_bytes: bytes) -> dict[str, Any]:
        """Validate and save user-uploaded Google OAuth client credentials.json."""
        try:
            data = json.loads(raw_bytes.decode("utf-8"))
        except Exception as exc:
            raise ValueError(f"Uploaded credentials file is not valid JSON: {exc}") from exc

        if not isinstance(data, dict) or ("installed" not in data and "web" not in data):
            raise ValueError(
                "Invalid Google OAuth credentials JSON. Download a Desktop App or Web Application "
                "OAuth 2.0 Client ID JSON from Google Cloud Console (must contain an 'installed' or 'web' key)."
            )

        client_block = data.get("installed") or data.get("web") or {}
        if not client_block.get("client_id") or not client_block.get("client_secret"):
            raise ValueError("Credentials JSON is missing 'client_id' or 'client_secret'.")

        self.cfg.credentials_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        client_type = "installed" if "installed" in data else "web"
        return {"ok": True, "client_type": client_type, "path": str(self.cfg.credentials_file)}

    def _refresh_relay_token_file(self, token_path: Path, data: dict[str, Any]) -> dict[str, Any] | None:
        """Refresh an expired relay-issued access token via the hosted OAuth relay (no local client_secret needed)."""
        relay_url = (data.get("relay_url") or self.cfg.oauth_relay_url or "").strip().rstrip("/")
        refresh_token = data.get("refresh_token")
        if not relay_url or not refresh_token:
            return None
        try:
            body = json.dumps({"refresh_token": refresh_token}).encode("utf-8")
            req = urllib.request.Request(
                f"{relay_url}/oauth/relay/refresh",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                if resp.status != 200:
                    return None
                refreshed = json.loads(resp.read().decode("utf-8"))
            if not refreshed.get("ok") or not refreshed.get("token"):
                return None
            data["token"] = refreshed["token"]
            if refreshed.get("expiry"):
                data["expiry"] = refreshed["expiry"]
            token_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            return data
        except Exception:
            return None

    def _load_google_credentials(self):
        token_path = self._token_file
        if not token_path.exists():
            return None
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        try:
            raw_data = json.loads(token_path.read_text(encoding="utf-8"))
        except Exception:
            return None

        # relay-issued token (access token + optional refresh via hosted relay, zero local client_secret!)
        if raw_data.get("relay_mode"):
            expiry_dt = None
            if raw_data.get("expiry"):
                try:
                    parsed = datetime.fromisoformat(str(raw_data["expiry"]).replace("Z", "+00:00"))
                    expiry_dt = parsed.astimezone(timezone.utc).replace(tzinfo=None)
                except Exception:
                    expiry_dt = None
            creds = Credentials(
                token=raw_data.get("token"),
                scopes=raw_data.get("scopes") or GOOGLE_SCOPES,
                expiry=expiry_dt,
            )
            if creds.expired and raw_data.get("refresh_token"):
                updated = self._refresh_relay_token_file(token_path, raw_data)
                if not updated:
                    return None
                new_exp = None
                if updated.get("expiry"):
                    try:
                        new_exp = datetime.fromisoformat(str(updated["expiry"]).replace("Z", "+00:00")).astimezone(
                            timezone.utc
                        ).replace(tzinfo=None)
                    except Exception:
                        new_exp = None
                creds = Credentials(
                    token=updated.get("token"),
                    scopes=updated.get("scopes") or GOOGLE_SCOPES,
                    expiry=new_exp,
                )
            return creds if creds.valid else None

        try:
            creds = Credentials.from_authorized_user_file(str(token_path), GOOGLE_SCOPES)
        except Exception:
            return None

        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                token_path.write_text(creds.to_json(), encoding="utf-8")
            except Exception:
                return None

        if creds and creds.valid:
            return creds
        return None

    def _create_google_flow(self, redirect_uri: str):
        from google_auth_oauthlib.flow import Flow

        if self.cfg.credentials_file.exists() and self.cfg.credentials_file.is_file():
            return Flow.from_client_secrets_file(
                str(self.cfg.credentials_file),
                scopes=GOOGLE_SCOPES,
                redirect_uri=redirect_uri,
            )
        return Flow.from_client_config(
            self._build_client_config_from_env(redirect_uri),
            scopes=GOOGLE_SCOPES,
            redirect_uri=redirect_uri,
        )

    def start_google_oauth(self, redirect_uri: str) -> dict[str, Any]:
        """Generate Google OAuth2 authorization URL for direct browser sign-in."""
        if not self.has_local_google_oauth():
            return {
                "ok": False,
                "error": (
                    "One-time Google Cloud OAuth Client ID is not configured yet. "
                    "Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to .env (or set OAUTH_RELAY_URL / place credentials.json), "
                    "then restart and click Sign in with Google Calendar."
                ),
            }
        try:
            flow = self._create_google_flow(redirect_uri)
            auth_url, state = flow.authorization_url(
                access_type="offline",
                include_granted_scopes="true",
                prompt="consent",
            )
            self._pending_oauth_flows[state] = flow
            return {"ok": True, "auth_url": auth_url, "state": state}
        except Exception as exc:
            return {"ok": False, "error": f"Failed to initialize Google OAuth flow: {exc}"}

    def finish_google_oauth(self, state: str, authorization_response_url: str) -> dict[str, Any]:
        """Exchange the OAuth callback authorization code for tokens and save token.json."""
        flow = self._pending_oauth_flows.pop(state, None)
        if flow is None:
            return {
                "ok": False,
                "error": "OAuth session expired or invalid state parameter. Please click 'Sign in with Google Calendar' again.",
            }
        try:
            os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"
            os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"
            flow.fetch_token(authorization_response=authorization_response_url)
            creds = flow.credentials
            self._token_file.write_text(creds.to_json(), encoding="utf-8")
            status = self.get_status(requested_mode="google")
            return {"ok": True, "status": status}
        except Exception as exc:
            return {"ok": False, "error": f"Google OAuth token exchange failed: {exc}"}

    # hosted oauth relay (server side and local client side)

    def _prune_relay_state(self) -> None:
        now = time.monotonic()
        self._pending_relay_flows = {k: v for k, v in self._pending_relay_flows.items() if now - v["created_at"] < 600}
        self._relay_exchange_codes = {k: v for k, v in self._relay_exchange_codes.items() if now - v["created_at"] < 90}
        self._pending_client_nonces = {k: ts for k, ts in self._pending_client_nonces.items() if now - ts < 600}

    def start_relay_server_oauth(self, relay_callback_uri: str, local_callback: str, nonce: str) -> dict[str, Any]:
        """Hosted server side: validate localhost callback and redirect user to Google consent screen."""
        self._prune_relay_state()
        if not self.has_local_google_oauth():
            return {"ok": False, "error": "Hosted relay does not have GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET configured."}
        valid, err = validate_local_relay_callback(local_callback)
        if not valid:
            return {"ok": False, "error": err}
        if not nonce or len(nonce) < 12 or len(nonce) > 128:
            return {"ok": False, "error": "Invalid CSRF nonce."}
        try:
            flow = self._create_google_flow(relay_callback_uri)
            auth_url, state = flow.authorization_url(
                access_type="offline",
                include_granted_scopes="true",
                prompt="consent",
            )
            self._pending_relay_flows[state] = {
                "flow": flow,
                "local_callback": local_callback.strip(),
                "nonce": nonce.strip(),
                "created_at": time.monotonic(),
            }
            return {"ok": True, "auth_url": auth_url, "state": state}
        except Exception as exc:
            return {"ok": False, "error": f"Failed to start relay OAuth flow: {exc}"}

    def finish_relay_server_oauth(self, state: str, authorization_response_url: str) -> dict[str, Any]:
        """Hosted server side: exchange Google code and mint a one-time 90s exchange_code for localhost."""
        self._prune_relay_state()
        entry = self._pending_relay_flows.pop(state, None)
        if not entry:
            return {"ok": False, "error": "Relay OAuth session expired or invalid state."}
        try:
            os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"
            os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"
            flow = entry["flow"]
            flow.fetch_token(authorization_response=authorization_response_url)
            creds = flow.credentials
            expiry_iso = (
                creds.expiry.replace(tzinfo=timezone.utc).isoformat()
                if getattr(creds, "expiry", None) is not None
                else None
            )
            exchange_code = secrets.token_urlsafe(32)
            self._relay_exchange_codes[exchange_code] = {
                "token_payload": {
                    "token": creds.token,
                    "refresh_token": creds.refresh_token,
                    "expiry": expiry_iso,
                    "scopes": list(creds.scopes or GOOGLE_SCOPES),
                },
                "created_at": time.monotonic(),
            }
            qs = urllib.parse.urlencode({"exchange_code": exchange_code, "nonce": entry["nonce"]})
            return {"ok": True, "redirect_url": f"{entry['local_callback']}?{qs}"}
        except Exception as exc:
            return {"ok": False, "error": f"Relay OAuth token exchange failed: {exc}"}

    def consume_relay_exchange_code(self, exchange_code: str) -> dict[str, Any]:
        """Hosted server side: return token payload ONCE and delete the single-use exchange_code."""
        self._prune_relay_state()
        entry = self._relay_exchange_codes.pop((exchange_code or "").strip(), None)
        if not entry:
            return {"ok": False, "error": "Invalid or expired exchange_code."}
        return {"ok": True, **entry["token_payload"]}

    def refresh_token_via_server(self, refresh_token: str) -> dict[str, Any]:
        """Hosted server side: refresh an access token using the server's hidden client_secret."""
        if not self.has_local_google_oauth():
            return {"ok": False, "error": "Server OAuth credentials are not configured."}
        if not refresh_token or not isinstance(refresh_token, str):
            return {"ok": False, "error": "Missing refresh_token."}
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials

            client_id = self.cfg.google_client_id
            client_secret = self.cfg.google_client_secret
            if (not client_id or not client_secret) and self.cfg.credentials_file.exists():
                raw = json.loads(self.cfg.credentials_file.read_text(encoding="utf-8"))
                blk = raw.get("web") or raw.get("installed") or {}
                client_id = blk.get("client_id", "")
                client_secret = blk.get("client_secret", "")

            creds = Credentials(
                token=None,
                refresh_token=refresh_token.strip(),
                token_uri="https://oauth2.googleapis.com/token",
                client_id=client_id,
                client_secret=client_secret,
                scopes=GOOGLE_SCOPES,
            )
            creds.refresh(Request())
            expiry_iso = (
                creds.expiry.replace(tzinfo=timezone.utc).isoformat()
                if getattr(creds, "expiry", None) is not None
                else None
            )
            return {"ok": True, "token": creds.token, "expiry": expiry_iso}
        except Exception as exc:
            return {"ok": False, "error": f"Failed to refresh Google access token: {exc}"}

    def start_relay_client_oauth(self, local_callback_uri: str) -> dict[str, Any]:
        """Local client side: build redirect URL to hosted OAuth relay with fresh CSRF nonce."""
        self._prune_relay_state()
        if not self.has_oauth_relay():
            return {"ok": False, "error": "OAUTH_RELAY_URL is not configured."}
        nonce = secrets.token_urlsafe(24)
        self._pending_client_nonces[nonce] = time.monotonic()
        qs = urllib.parse.urlencode({"local_callback": local_callback_uri, "nonce": nonce})
        return {"ok": True, "auth_url": f"{self.cfg.oauth_relay_url}/oauth/relay/start?{qs}", "nonce": nonce}

    def finish_relay_client_oauth(
        self,
        exchange_code: str,
        nonce: str,
        token_payload_override: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Local client side: verify CSRF nonce, exchange code over HTTPS, and save local relay token."""
        self._prune_relay_state()
        if not nonce or nonce not in self._pending_client_nonces:
            return {"ok": False, "error": "Invalid or expired OAuth CSRF nonce. Please click Sign in again."}
        self._pending_client_nonces.pop(nonce, None)

        if token_payload_override is not None:
            payload = token_payload_override
        else:
            if not self.has_oauth_relay():
                return {"ok": False, "error": "OAUTH_RELAY_URL is not configured."}
            try:
                body = json.dumps({"exchange_code": exchange_code}).encode("utf-8")
                req = urllib.request.Request(
                    f"{self.cfg.oauth_relay_url}/oauth/relay/exchange",
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=15.0) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
            except Exception as exc:
                return {"ok": False, "error": f"Failed to exchange relay code: {exc}"}

        if not payload.get("ok") or not payload.get("token"):
            return {"ok": False, "error": payload.get("error", "Relay did not return a valid token.")}

        saved = {
            "relay_mode": True,
            "relay_url": self.cfg.oauth_relay_url,
            "token": payload["token"],
            "refresh_token": payload.get("refresh_token"),
            "expiry": payload.get("expiry"),
            "scopes": payload.get("scopes") or GOOGLE_SCOPES,
        }
        self._token_file.write_text(json.dumps(saved, indent=2), encoding="utf-8")
        return {"ok": True, "status": self.get_status(requested_mode="google")}

    def disconnect_google(self) -> dict[str, Any]:
        """Sign out of Google Calendar: best-effort OAuth token revocation + delete local token.json."""
        revoked_remote = False
        if self._token_file.exists():
            try:
                token_data = json.loads(self._token_file.read_text(encoding="utf-8"))
                token_to_revoke = token_data.get("refresh_token") or token_data.get("token")
                if token_to_revoke:
                    req = urllib.request.Request(
                        "https://oauth2.googleapis.com/revoke",
                        data=urllib.parse.urlencode({"token": token_to_revoke}).encode("utf-8"),
                        headers={"Content-Type": "application/x-www-form-urlencoded"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=3.0) as resp:
                        revoked_remote = resp.status == 200
            except Exception:
                revoked_remote = False
            self._token_file.unlink(missing_ok=True)
        self._pending_oauth_flows.clear()
        return {
            "ok": True,
            "revoked_remote": revoked_remote,
            "message": "Signed out of Google Calendar and removed local OAuth token.",
        }

    def _get_google_service(self):
        creds = self._load_google_credentials()
        if not creds:
            return None
        from googleapiclient.discovery import build

        return build("calendar", "v3", credentials=creds, cache_discovery=False)

    # local sandbox calendar storage helpers

    def _ensure_sandbox_initialized(self) -> None:
        if self._sandbox_file.exists():
            return
        self.reset_sandbox(seed_demo_busy_slots=True)

    def _read_sandbox(self) -> dict[str, Any]:
        self._ensure_sandbox_initialized()
        try:
            return json.loads(self._sandbox_file.read_text(encoding="utf-8"))
        except Exception:
            self.reset_sandbox(seed_demo_busy_slots=True)
            return json.loads(self._sandbox_file.read_text(encoding="utf-8"))

    def _write_sandbox(self, data: dict[str, Any]) -> None:
        self._sandbox_file.parent.mkdir(parents=True, exist_ok=True)
        self._sandbox_file.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def reset_sandbox(self, seed_demo_busy_slots: bool = True) -> dict[str, Any]:
        """Reset local sandbox calendar, optionally seeding realistic existing commitments."""
        tz_name = get_system_timezone_name()
        tz = get_zone(tz_name)
        now = datetime.now(tz)
        events: list[dict[str, Any]] = []

        if seed_demo_busy_slots:
            # seed two realistic existing commitments over the upcoming week so conflict detection works out of the box
            tomorrow = (now + timedelta(days=1)).replace(hour=18, minute=30, second=0, microsecond=0)
            in_three_days = (now + timedelta(days=3)).replace(hour=19, minute=0, second=0, microsecond=0)
            events = [
                {
                    "id": "sandbox_busy_1",
                    "title": "Existing Commitment: Part-Time Lab Shift",
                    "start_iso": tomorrow.isoformat(),
                    "end_iso": (tomorrow + timedelta(hours=2)).isoformat(),
                    "description": "Pre-existing calendar commitment to test autonomous conflict avoidance.",
                    "html_link": "",
                    "event_type": "external",
                    "course_code": "",
                    "source": "user_existing",
                    "fingerprint": "",
                    "color_id": "8",
                    "reminders": [{"method": "popup", "minutes": 15}],
                },
                {
                    "id": "sandbox_busy_2",
                    "title": "Existing Commitment: Study Group / Family Dinner",
                    "start_iso": in_three_days.isoformat(),
                    "end_iso": (in_three_days + timedelta(hours=1, minutes=30)).isoformat(),
                    "description": "Pre-existing evening event on user's calendar.",
                    "html_link": "",
                    "event_type": "external",
                    "course_code": "",
                    "source": "user_existing",
                    "fingerprint": "",
                    "color_id": "8",
                    "reminders": [{"method": "popup", "minutes": 30}],
                },
            ]

        payload = {
            "user_email": "sandbox.student@local.demo",
            "timezone": tz_name,
            "calendar_summary": "Local Sandbox Calendar (Offline Preview)",
            "events": events,
        }
        self._write_sandbox(payload)
        return {"ok": True, "seeded_events": len(events), "timezone": tz_name}

    def add_sandbox_busy_conflict(self, minutes_from_now: int = 2, duration_seconds: int = 20) -> dict[str, Any]:
        """Inject a busy block inside the upcoming 1-minute demo window to showcase live conflict avoidance."""
        data = self._read_sandbox()
        tz = get_zone(data.get("timezone") or get_system_timezone_name())
        start = datetime.now(tz).replace(microsecond=0) + timedelta(minutes=minutes_from_now, seconds=20)
        end = start + timedelta(seconds=duration_seconds)
        ev = {
            "id": f"sandbox_conflict_{uuid.uuid4().hex[:6]}",
            "title": "Existing Busy Event: Advisor Quick Check-In",
            "start_iso": start.isoformat(),
            "end_iso": end.isoformat(),
            "description": "Injected busy block to demonstrate the AI Agent detecting a calendar conflict and rescheduling autonomously.",
            "html_link": "",
            "event_type": "external",
            "course_code": "",
            "source": "user_existing",
            "fingerprint": "",
            "color_id": "8",
            "reminders": [],
        }
        data["events"].append(ev)
        self._write_sandbox(data)
        return {"ok": True, "event": ev}

    # unified calendar crud operations

    def resolve_active_mode(self, requested_mode: str = "auto") -> str:
        """Choose 'google_calendar' or 'sandbox' cleanly."""
        if requested_mode == "sandbox":
            return "sandbox"
        if requested_mode == "google":
            return "google_calendar" if self._load_google_credentials() else "sandbox"
        # auto: use google calendar whenever connected, else sandbox
        return "google_calendar" if self._load_google_credentials() else "sandbox"

    def get_status(self, requested_mode: str = "auto") -> dict[str, Any]:
        google_configured = self.has_google_credentials_file()
        sandbox_data = self._read_sandbox()
        service = self._get_google_service()

        if service is not None:
            try:
                cal = service.calendars().get(calendarId="primary").execute()
                active = "sandbox" if requested_mode == "sandbox" else "google_calendar"
                return {
                    "mode": active,
                    "google_configured": google_configured,
                    "google_connected": True,
                    "user_email": cal.get("id"),
                    "timezone": cal.get("timeZone") or get_system_timezone_name(),
                    "calendar_summary": cal.get("summary") or "Primary Google Calendar",
                    "event_count_sandbox": len(sandbox_data.get("events", [])),
                    "detail": (
                        f"Connected to Google Calendar ({cal.get('id')}). Email reminders will be sent automatically by Google Calendar."
                        if active == "google_calendar"
                        else f"Google Calendar ({cal.get('id')}) is signed in, but Sandbox mode is currently selected."
                    ),
                }
            except Exception as exc:
                return {
                    "mode": "sandbox",
                    "google_configured": google_configured,
                    "google_connected": False,
                    "user_email": None,
                    "timezone": sandbox_data.get("timezone") or get_system_timezone_name(),
                    "calendar_summary": sandbox_data.get("calendar_summary"),
                    "event_count_sandbox": len(sandbox_data.get("events", [])),
                    "detail": f"Google Calendar token could not be verified ({exc}). Using Local Sandbox mode.",
                }

        return {
            "mode": "sandbox",
            "google_configured": google_configured,
            "google_connected": False,
            "user_email": sandbox_data.get("user_email"),
            "timezone": sandbox_data.get("timezone") or get_system_timezone_name(),
            "calendar_summary": sandbox_data.get("calendar_summary"),
            "event_count_sandbox": len(sandbox_data.get("events", [])),
            "detail": (
                "Google credentials.json is ready — click 'Connect Google Calendar' to sign in with your Google email."
                if google_configured
                else "Running in Local Calendar Sandbox mode. Add credentials.json and connect Google Calendar anytime for live Gmail reminders."
            ),
        }

    def list_events(
        self,
        start_iso: str,
        end_iso: str,
        requested_mode: str = "auto",
        max_results: int = 200,
    ) -> dict[str, Any]:
        """List calendar events in [start_iso, end_iso] from Google Calendar or Sandbox."""
        active_mode = self.resolve_active_mode(requested_mode)
        status = self.get_status(requested_mode)
        tz_name = status["timezone"]

        try:
            start_dt = parse_iso_datetime(start_iso, tz_name)
            end_dt = parse_iso_datetime(end_iso, tz_name)
        except Exception as exc:
            return {"ok": False, "error": f"Invalid start_iso/end_iso range: {exc}"}

        if active_mode == "google_calendar":
            service = self._get_google_service()
            if service is None:
                return {"ok": False, "error": "Google Calendar is not authenticated. Sign in first."}
            try:
                resp = (
                    service.events()
                    .list(
                        calendarId="primary",
                        timeMin=start_dt.isoformat(),
                        timeMax=end_dt.isoformat(),
                        singleEvents=True,
                        orderBy="startTime",
                        maxResults=min(max_results, 250),
                    )
                    .execute()
                )
                items = [_normalize_google_event(ev) for ev in resp.get("items", [])]
                return {
                    "ok": True,
                    "mode": "google_calendar",
                    "user_email": status["user_email"],
                    "timezone": tz_name,
                    "count": len(items),
                    "events": items,
                }
            except Exception as exc:
                return {"ok": False, "error": f"Google Calendar API error while listing events: {exc}"}

        # sandbox mode
        data = self._read_sandbox()
        matched: list[dict[str, Any]] = []
        for ev in data.get("events", []):
            try:
                ev_s = parse_iso_datetime(ev["start_iso"], tz_name)
                ev_e = parse_iso_datetime(ev["end_iso"], tz_name)
                if ev_s < end_dt and ev_e > start_dt:
                    matched.append(ev)
            except Exception:
                continue
        matched.sort(key=lambda x: x.get("start_iso", ""))
        return {
            "ok": True,
            "mode": "sandbox",
            "user_email": status["user_email"],
            "timezone": tz_name,
            "count": len(matched),
            "events": matched[:max_results],
        }

    def list_all_sandbox_events(self) -> list[dict[str, Any]]:
        data = self._read_sandbox()
        events = list(data.get("events", []))
        events.sort(key=lambda x: x.get("start_iso", ""))
        return events

    def create_event(
        self,
        *,
        title: str,
        start_iso: str,
        end_iso: str,
        description: str,
        event_type: str = "study_session",
        course_code: str = "GENERAL",
        reminder_email_minutes: list[int] | None = None,
        reminder_popup_minutes: list[int] | None = None,
        color_id: str | None = None,
        requested_mode: str = "auto",
        skip_if_duplicate: bool = True,
    ) -> dict[str, Any]:
        """Create one calendar event with explicit email + popup reminders and idempotent deduplication."""
        active_mode = self.resolve_active_mode(requested_mode)
        status = self.get_status(requested_mode)
        tz_name = status["timezone"]

        try:
            start_dt = parse_iso_datetime(start_iso, tz_name)
            end_dt = parse_iso_datetime(end_iso, tz_name)
        except Exception as exc:
            return {"ok": False, "error": f"Invalid timestamp for '{title}': {exc}"}

        if end_dt <= start_dt:
            return {"ok": False, "error": f"Event '{title}' end_iso must be after start_iso."}

        ev_type = (event_type or "study_session").strip().lower()
        overrides = _build_reminder_overrides(reminder_email_minutes, reminder_popup_minutes)
        fingerprint = compute_event_fingerprint(course_code, title, start_dt.isoformat())
        resolved_color = color_id or EVENT_TYPE_COLORS.get(ev_type, "9")

        if active_mode == "google_calendar":
            service = self._get_google_service()
            if service is None:
                return {"ok": False, "error": "Google Calendar is not authenticated."}

            # idempotency check against existing private fingerprint
            if skip_if_duplicate:
                try:
                    existing_check = (
                        service.events()
                        .list(
                            calendarId="primary",
                            privateExtendedProperty=f"fingerprint={fingerprint}",
                            maxResults=5,
                        )
                        .execute()
                    )
                    existing_items = existing_check.get("items", [])
                    if existing_items:
                        return {
                            "ok": True,
                            "skipped_duplicate": True,
                            "mode": "google_calendar",
                            "event": _normalize_google_event(existing_items[0]),
                            "message": f"Skipped duplicate event '{title}' (already on Google Calendar).",
                        }
                except Exception:
                    pass

            body = {
                "summary": title.strip(),
                "description": description.strip(),
                "start": {"dateTime": start_dt.isoformat(), "timeZone": tz_name},
                "end": {"dateTime": end_dt.isoformat(), "timeZone": tz_name},
                "colorId": str(resolved_color),
                "reminders": {
                    "useDefault": False,
                    "overrides": overrides,
                },
                "extendedProperties": {
                    "private": {
                        "source": "course_planner_ai_agent",
                        "course_code": course_code.strip().upper() or "GENERAL",
                        "event_type": ev_type,
                        "fingerprint": fingerprint,
                    }
                },
            }
            try:
                created = service.events().insert(calendarId="primary", body=body).execute()
                return {
                    "ok": True,
                    "skipped_duplicate": False,
                    "mode": "google_calendar",
                    "user_email": status["user_email"],
                    "event": _normalize_google_event(created),
                }
            except Exception as exc:
                return {"ok": False, "error": f"Google Calendar insert error for '{title}': {exc}"}

        # sandbox mode
        data = self._read_sandbox()
        if skip_if_duplicate:
            for existing in data.get("events", []):
                if existing.get("fingerprint") == fingerprint:
                    return {
                        "ok": True,
                        "skipped_duplicate": True,
                        "mode": "sandbox",
                        "event": existing,
                        "message": f"Skipped duplicate event '{title}' (already in sandbox calendar).",
                    }

        email_fire_times = [
            (start_dt - timedelta(minutes=o["minutes"])).isoformat()
            for o in overrides
            if o["method"] == "email"
        ]
        new_event = {
            "id": f"sbx_{uuid.uuid4().hex[:10]}",
            "title": title.strip(),
            "start_iso": start_dt.isoformat(),
            "end_iso": end_dt.isoformat(),
            "description": description.strip(),
            "html_link": "",
            "event_type": ev_type,
            "course_code": course_code.strip().upper() or "GENERAL",
            "source": "course_planner_ai_agent",
            "fingerprint": fingerprint,
            "color_id": str(resolved_color),
            "reminders": overrides,
            "simulated_email_triggers": email_fire_times,
        }
        data["events"].append(new_event)
        self._write_sandbox(data)
        return {
            "ok": True,
            "skipped_duplicate": False,
            "mode": "sandbox",
            "user_email": data.get("user_email"),
            "event": new_event,
        }

    def create_events_batch(
        self,
        events: list[dict[str, Any]],
        requested_mode: str = "auto",
    ) -> dict[str, Any]:
        """Batch-create validated course events with email reminders and duplicate protection."""
        if not events:
            return {"ok": False, "error": "Events list is empty."}

        created: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []

        for item in events:
            res = self.create_event(
                title=item.get("title", ""),
                start_iso=item.get("start_iso", ""),
                end_iso=item.get("end_iso", ""),
                description=item.get("description", ""),
                event_type=item.get("event_type", "study_session"),
                course_code=item.get("course_code", "GENERAL"),
                reminder_email_minutes=item.get("reminder_email_minutes"),
                reminder_popup_minutes=item.get("reminder_popup_minutes"),
                color_id=item.get("color_id"),
                requested_mode=requested_mode,
                skip_if_duplicate=True,
            )
            if not res.get("ok"):
                failed.append({"title": item.get("title", ""), "error": res.get("error", "Unknown error")})
            elif res.get("skipped_duplicate"):
                skipped.append(res["event"])
            else:
                created.append(res["event"])

        status = self.get_status(requested_mode)
        return {
            "ok": len(failed) == 0,
            "mode": status["mode"],
            "user_email": status["user_email"],
            "created_count": len(created),
            "skipped_duplicate_count": len(skipped),
            "failed_count": len(failed),
            "created_events": created,
            "skipped_events": skipped,
            "failed_events": failed,
        }

    def update_event(
        self,
        event_id: str,
        *,
        title: str | None = None,
        start_iso: str | None = None,
        end_iso: str | None = None,
        description: str | None = None,
        reminder_email_minutes: list[int] | None = None,
        reminder_popup_minutes: list[int] | None = None,
        requested_mode: str = "auto",
    ) -> dict[str, Any]:
        """Update an existing calendar event (e.g., rescheduling or editing reminders)."""
        active_mode = self.resolve_active_mode(requested_mode)
        status = self.get_status(requested_mode)
        tz_name = status["timezone"]

        if active_mode == "google_calendar":
            service = self._get_google_service()
            if service is None:
                return {"ok": False, "error": "Google Calendar is not authenticated."}
            try:
                existing = service.events().get(calendarId="primary", eventId=event_id).execute()
                if title is not None:
                    existing["summary"] = title.strip()
                if description is not None:
                    existing["description"] = description.strip()
                if start_iso is not None:
                    s_dt = parse_iso_datetime(start_iso, tz_name)
                    existing["start"] = {"dateTime": s_dt.isoformat(), "timeZone": tz_name}
                if end_iso is not None:
                    e_dt = parse_iso_datetime(end_iso, tz_name)
                    existing["end"] = {"dateTime": e_dt.isoformat(), "timeZone": tz_name}
                if reminder_email_minutes is not None or reminder_popup_minutes is not None:
                    existing["reminders"] = {
                        "useDefault": False,
                        "overrides": _build_reminder_overrides(reminder_email_minutes, reminder_popup_minutes),
                    }
                updated = service.events().update(calendarId="primary", eventId=event_id, body=existing).execute()
                return {"ok": True, "mode": "google_calendar", "event": _normalize_google_event(updated)}
            except Exception as exc:
                return {"ok": False, "error": f"Failed to update Google Calendar event '{event_id}': {exc}"}

        data = self._read_sandbox()
        for ev in data.get("events", []):
            if ev.get("id") == event_id:
                if title is not None:
                    ev["title"] = title.strip()
                if description is not None:
                    ev["description"] = description.strip()
                if start_iso is not None:
                    ev["start_iso"] = parse_iso_datetime(start_iso, tz_name).isoformat()
                if end_iso is not None:
                    ev["end_iso"] = parse_iso_datetime(end_iso, tz_name).isoformat()
                if reminder_email_minutes is not None or reminder_popup_minutes is not None:
                    ev["reminders"] = _build_reminder_overrides(reminder_email_minutes, reminder_popup_minutes)
                self._write_sandbox(data)
                return {"ok": True, "mode": "sandbox", "event": ev}
        return {"ok": False, "error": f"Event '{event_id}' not found in sandbox calendar."}

    def delete_event(self, event_id: str, requested_mode: str = "auto") -> dict[str, Any]:
        """Delete a single event by ID."""
        active_mode = self.resolve_active_mode(requested_mode)
        if active_mode == "google_calendar":
            service = self._get_google_service()
            if service is None:
                return {"ok": False, "error": "Google Calendar is not authenticated."}
            try:
                service.events().delete(calendarId="primary", eventId=event_id).execute()
                return {"ok": True, "mode": "google_calendar", "deleted_event_id": event_id}
            except Exception as exc:
                return {"ok": False, "error": f"Failed to delete Google Calendar event '{event_id}': {exc}"}

        data = self._read_sandbox()
        before = len(data.get("events", []))
        data["events"] = [ev for ev in data.get("events", []) if ev.get("id") != event_id]
        if len(data["events"]) == before:
            return {"ok": False, "error": f"Event '{event_id}' not found."}
        self._write_sandbox(data)
        return {"ok": True, "mode": "sandbox", "deleted_event_id": event_id}

    def clear_agent_events(
        self,
        course_code: str | None = None,
        requested_mode: str = "auto",
    ) -> dict[str, Any]:
        """Remove events previously scheduled by Course Planner AI Agent (safe rollback/cleanup)."""
        active_mode = self.resolve_active_mode(requested_mode)
        norm_course = course_code.strip().upper() if course_code else None

        if active_mode == "google_calendar":
            service = self._get_google_service()
            if service is None:
                return {"ok": False, "error": "Google Calendar is not authenticated."}
            props = ["source=course_planner_ai_agent"]
            if norm_course:
                props.append(f"course_code={norm_course}")
            try:
                resp = (
                    service.events()
                    .list(calendarId="primary", privateExtendedProperty=props, maxResults=250)
                    .execute()
                )
                items = resp.get("items", [])
                deleted_ids = []
                for ev in items:
                    service.events().delete(calendarId="primary", eventId=ev["id"]).execute()
                    deleted_ids.append(ev["id"])
                return {
                    "ok": True,
                    "mode": "google_calendar",
                    "deleted_count": len(deleted_ids),
                    "course_code_filter": norm_course,
                }
            except Exception as exc:
                return {"ok": False, "error": f"Failed to clear Google Calendar events: {exc}"}

        data = self._read_sandbox()
        kept = []
        removed = 0
        for ev in data.get("events", []):
            is_agent = ev.get("source") == "course_planner_ai_agent"
            matches_course = (norm_course is None) or (ev.get("course_code", "").upper() == norm_course)
            if is_agent and matches_course:
                removed += 1
            else:
                kept.append(ev)
        data["events"] = kept
        self._write_sandbox(data)
        return {
            "ok": True,
            "mode": "sandbox",
            "deleted_count": removed,
            "course_code_filter": norm_course,
        }

    # rfc 5545 .ics export with email and popup alarms

    def export_agent_events_ics(
        self,
        course_name: str = "Course_Plan",
        requested_mode: str = "auto",
    ) -> dict[str, Any]:
        """Export all agent-scheduled events into a portable .ics calendar file with VALARM reminders."""
        active_mode = self.resolve_active_mode(requested_mode)
        status = self.get_status(requested_mode)
        tz_name = status["timezone"]
        events: list[dict[str, Any]] = []

        if active_mode == "google_calendar":
            service = self._get_google_service()
            if service is not None:
                try:
                    resp = (
                        service.events()
                        .list(
                            calendarId="primary",
                            privateExtendedProperty="source=course_planner_ai_agent",
                            maxResults=250,
                        )
                        .execute()
                    )
                    events = [_normalize_google_event(ev) for ev in resp.get("items", [])]
                except Exception:
                    events = []
        else:
            events = [
                ev
                for ev in self.list_all_sandbox_events()
                if ev.get("source") == "course_planner_ai_agent"
            ]

        if not events:
            return {"ok": False, "error": "No Course Planner Agent events found to export."}

        def _ics_escape(txt: str) -> str:
            return (
                (txt or "")
                .replace("\\", "\\\\")
                .replace(";", "\\;")
                .replace(",", "\\,")
                .replace("\r\n", "\\n")
                .replace("\n", "\\n")
            )

        def _to_utc_stamp(iso_val: str) -> str:
            dt = parse_iso_datetime(iso_val, tz_name).astimezone(ZoneInfo("UTC"))
            return dt.strftime("%Y%m%dT%H%M%SZ")

        now_stamp = datetime.now(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ")
        lines = [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Course Planner AI Agent//EN",
            "CALSCALE:GREGORIAN",
            "METHOD:PUBLISH",
        ]
        for ev in events:
            try:
                dt_start = _to_utc_stamp(ev["start_iso"])
                dt_end = _to_utc_stamp(ev["end_iso"])
            except Exception:
                continue
            uid = f"{ev.get('id') or uuid.uuid4().hex}@course-planner-agent"
            lines.extend(
                [
                    "BEGIN:VEVENT",
                    f"UID:{uid}",
                    f"DTSTAMP:{now_stamp}",
                    f"DTSTART:{dt_start}",
                    f"DTEND:{dt_end}",
                    f"SUMMARY:{_ics_escape(ev.get('title', 'Course Event'))}",
                    f"DESCRIPTION:{_ics_escape(ev.get('description', ''))}",
                ]
            )
            for rem in ev.get("reminders") or [{"method": "email", "minutes": 60}]:
                mins = int(rem.get("minutes", 60))
                action = "EMAIL" if rem.get("method") == "email" else "DISPLAY"
                lines.extend(
                    [
                        "BEGIN:VALARM",
                        f"ACTION:{action}",
                        f"TRIGGER:-PT{mins}M",
                        f"DESCRIPTION:{_ics_escape(ev.get('title', 'Course Reminder'))}",
                        "END:VALARM",
                    ]
                )
            lines.append("END:VEVENT")
        lines.append("END:VCALENDAR")

        safe_slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in course_name).strip("_") or "Course_Plan"
        filename = f"{safe_slug}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.ics"
        out_path = self.cfg.exports_dir / filename
        out_path.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")

        return {
            "ok": True,
            "filename": filename,
            "path": str(out_path.resolve()),
            "download_url": f"/api/exports/{filename}",
            "event_count": len(events),
        }
