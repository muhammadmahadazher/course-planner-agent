"""Pydantic schemas for uploaded files, calendar events, agent traces, and API requests."""

from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


EventCategory = Literal[
    "deadline",
    "exam",
    "quiz",
    "assignment",
    "project",
    "study_session",
    "milestone_check",
    "lecture",
    "other",
]


class FileRecord(BaseModel):
    """Metadata for a file registered in the workspace upload registry."""

    file_id: str
    original_filename: str
    stored_path: str
    size_bytes: int
    claimed_extension: str
    detected_format: str = "unknown"
    is_valid: bool = False
    validation_error: str | None = None
    converted_from_file_id: str | None = None


class AgentRunRequest(BaseModel):
    """Request payload for launching an autonomous course-planning agent run."""

    session_id: str | None = None
    file_id: str | None = None
    file_ids: list[str] = Field(default_factory=list)
    user_message: str = Field(default="")
    gemini_api_key: str | None = None
    model: str | None = None
    study_preferences: str = Field(
        default="Prefer evening study sessions (18:00-21:00) on weekdays and flexible weekend blocks; always include email reminders."
    )
    calendar_mode: Literal["auto", "google", "sandbox"] = "auto"
    test_1min_mode: bool = False


class AgentTraceStep(BaseModel):
    """One observable step in the multi-tool AI agent execution trace."""

    step_index: int
    turn: int
    kind: Literal["thought", "tool_call", "tool_result", "error", "final_response"]
    tool_name: str | None = None
    tool_args: dict[str, Any] | None = None
    content: Any = None
    duration_ms: int | None = None
    timestamp_iso: str
