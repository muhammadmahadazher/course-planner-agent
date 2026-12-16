"""Configuration, directory management, and runtime environment settings."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from tzlocal import get_localzone_name


def find_project_root() -> Path:
    """Resolve the repository root directory reliably from any working directory."""
    env_root = os.getenv("COURSE_PLANNER_ROOT")
    if env_root:
        return Path(env_root).resolve()

    here = Path(__file__).resolve()
    for parent in [here.parent, *here.parents]:
        if (parent / "pyproject.toml").exists() or (parent / "agent_core.py").exists():
            return parent
    return Path.cwd().resolve()


PROJECT_ROOT = find_project_root()
load_dotenv(PROJECT_ROOT / ".env", override=False)


def get_system_timezone_name() -> str:
    """Return a valid IANA timezone name (never crashing on obscure OS configs)."""
    configured = os.getenv("DEFAULT_TIMEZONE", "").strip()
    if configured:
        try:
            ZoneInfo(configured)
            return configured
        except Exception:
            pass
    try:
        tz_name = get_localzone_name()
        if tz_name:
            ZoneInfo(tz_name)
            return tz_name
    except Exception:
        pass
    return "UTC"


DEFAULT_OAUTH_RELAY_URL = "https://mma08-course-planner-agent.hf.space"


@dataclass
class AppConfig:
    """Centralized runtime settings."""

    project_root: Path = field(default_factory=lambda: PROJECT_ROOT)
    gemini_api_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", "").strip())
    gemini_model: str = field(
        default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    )
    google_client_id: str = field(default_factory=lambda: os.getenv("GOOGLE_CLIENT_ID", "").strip())
    google_client_secret: str = field(default_factory=lambda: os.getenv("GOOGLE_CLIENT_SECRET", "").strip())
    oauth_relay_url: str = field(
        default_factory=lambda: (
            ""
            if os.getenv("SPACE_ID", "").strip()
            else os.getenv("OAUTH_RELAY_URL", DEFAULT_OAUTH_RELAY_URL).strip().rstrip("/")
        )
    )
    multi_user_sessions: bool = field(
        default_factory=lambda: (
            os.getenv("MULTI_USER_SESSIONS", "").strip().lower() in {"1", "true", "yes"}
            or os.getenv("RENDER", "").strip().lower() in {"1", "true", "yes"}
            or bool(os.getenv("SPACE_ID", "").strip())
        )
    )
    app_host: str = field(default_factory=lambda: os.getenv("APP_HOST", "127.0.0.1").strip() or "127.0.0.1")
    app_port: int = field(default_factory=lambda: int(os.getenv("PORT") or os.getenv("APP_PORT", "8000")))
    max_upload_bytes: int = 25 * 1024 * 1024  # 25 MB hard safety cap
    max_agent_turns: int = 24

    @property
    def runtime_dir(self) -> Path:
        raw = os.getenv("RUNTIME_DATA_DIR", "").strip()
        if raw:
            return Path(raw).resolve()
        if os.getenv("SPACE_ID", "").strip():
            return Path(tempfile.gettempdir()) / "course_planner_runtime"
        return self.project_root / "runtime_data"

    @property
    def uploads_dir(self) -> Path:
        return self.runtime_dir / "uploads"

    @property
    def converted_dir(self) -> Path:
        return self.runtime_dir / "converted"

    @property
    def exports_dir(self) -> Path:
        return self.runtime_dir / "exports"

    @property
    def demos_dir(self) -> Path:
        return self.project_root / "demos"

    @property
    def sandbox_calendar_file(self) -> Path:
        return self.runtime_dir / "sandbox_calendar.json"

    @property
    def credentials_file(self) -> Path:
        raw = os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json").strip() or "credentials.json"
        p = Path(raw)
        resolved = p if p.is_absolute() else (self.project_root / p)
        if resolved.exists():
            return resolved
        # auto-detect google cloud's default downloaded filename (client_secret_*.json)
        for candidate in sorted(self.project_root.glob("client_secret*.json")):
            if candidate.is_file():
                return candidate
        return resolved

    @property
    def token_file(self) -> Path:
        raw = os.getenv("GOOGLE_TOKEN_FILE", "token.json").strip() or "token.json"
        p = Path(raw)
        return p if p.is_absolute() else (self.project_root / p)

    @property
    def sessions_dir(self) -> Path:
        return self.runtime_dir / "sessions"

    def session_token_file(self, user_key: str | None = None) -> Path:
        if not self.multi_user_sessions or not user_key:
            return self.token_file
        safe = "".join(c for c in user_key if c.isalnum() or c in "-_")[:48] or "anon"
        d = self.sessions_dir / safe
        d.mkdir(parents=True, exist_ok=True)
        return d / "token.json"

    def session_sandbox_file(self, user_key: str | None = None) -> Path:
        if not self.multi_user_sessions or not user_key:
            return self.sandbox_calendar_file
        safe = "".join(c for c in user_key if c.isalnum() or c in "-_")[:48] or "anon"
        d = self.sessions_dir / safe
        d.mkdir(parents=True, exist_ok=True)
        return d / "sandbox_calendar.json"

    def ensure_directories(self) -> None:
        for directory in (
            self.runtime_dir,
            self.uploads_dir,
            self.converted_dir,
            self.exports_dir,
            self.demos_dir,
            self.sessions_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


config = AppConfig()
config.ensure_directories()
