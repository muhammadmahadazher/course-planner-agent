"""
================================================================================
COURSE PLANNER AI AGENT — COMPLETE SINGLE-FILE AGENT CORE (`agent_core.py`)
================================================================================

This single file contains the ENTIRE autonomous AI Agent logic so readers and
evaluators can inspect how the agent thinks, branches across scenarios, invokes
multiple tools, self-corrects conflicts, and tracks live API/tool call metrics
without jumping across many files.

Supporting infrastructure (Google Calendar OAuth2, PDF/Word file conversion,
conflict math, and the Web UI) is kept cleanly separated in `services/` and `gui/`.

--------------------------------------------------------------------------------
SCENARIO-TO-TOOL ROUTING MATRIX (Why this is an AI Agent, NOT a plain function)
--------------------------------------------------------------------------------
Scenario 1 — Standard PDF Syllabus
  inspect_uploaded_file -> extract_pdf_text -> get_current_datetime +
  get_calendar_status -> list_calendar_events -> analyze_schedule_and_conflicts
  -> create_calendar_events_batch (with email reminders) -> export_schedule_ics

Scenario 2 — Microsoft Word (.docx / .doc) Syllabus
  inspect_uploaded_file (detects requires_pdf_conversion=True) ->
  convert_word_to_pdf -> extract_pdf_text (on converted PDF) -> ... -> schedule

Scenario 3 — Scanned / Image-Only PDF
  inspect_uploaded_file -> extract_pdf_text (flags is_scanned_pdf=True) ->
  extract_scanned_pdf_with_gemini (multimodal OCR fallback) -> ... -> schedule

Scenario 4 — Invalid, Spoofed, Encrypted, or Non-Syllabus File (Edge Cases)
  inspect_uploaded_file (fails magic-byte/size/encryption check) -> STOP early
  OR extract_pdf_text (reads cafe receipt/invoice) -> Semantic refusal -> STOP
  (0 calendar events created; calendar stays clean!)

Scenario 5 — Multi-Course Overlapping Semester / 1-Minute Sprint
  Parallel inspect_uploaded_file on N files -> convert any .docx -> extract all
  -> list_calendar_events -> analyze_schedule_and_conflicts (detects overlaps /
  same-day exam crunches / missing study prep) -> SELF-CORRECT schedule loop ->
  re-verify ok=True -> create_calendar_events_batch -> export_schedule_ics

Scenario 6 — Conversational Follow-Up Edits (Stateful Session)
  User says "Move Quiz 1 earlier" or "Clear SE-305 events" ->
  list_calendar_events -> update_calendar_event / delete_calendar_event /
  clear_agent_scheduled_events
================================================================================
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

# Ensure repository root is importable when running `python agent_core.py` directly
_ROOT_DIR = Path(__file__).resolve().parent
if str(_ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(_ROOT_DIR))

from services.calendar_service import CalendarManager
from services.config import AppConfig, config as default_config
from services.documents import (
    FileRegistry,
    convert_word_to_pdf,
    extract_pdf_text,
    extract_scanned_pdf_with_gemini,
    inspect_uploaded_file,
)
from services.scheduler import analyze_schedule_and_conflicts, get_zone

EventCallback = Callable[[dict[str, Any]], None]


# ==============================================================================
# 1. SYSTEM PROMPT & SCENARIO DECISION POLICY
# ==============================================================================

SYSTEM_PROMPT = """You are **Course Planner AI**, an autonomous multi-tool academic planning agent powered by Google Gemini.

### YOUR CORE AUTONOMOUS JOB DESCRIPTION
Real university syllabi ONLY list raw course topics, lecture weeks, assignments, quizzes, projects, and exam dates/weights — they will NEVER tell you to set email reminders, add study blocks, check conflicts, or convert files. **Designing the complete study plan, distributing preparation across one or multiple simultaneous courses, preventing conflicts, writing rich actionable descriptions, and configuring automated Google Calendar email notifications IS YOUR OWN AUTONOMOUS RESPONSIBILITY.**

### SCENARIO-BASED MULTI-TOOL WORKFLOW (Never fabricate tool outputs!)

1. **Scenario Gate — Validate Every Uploaded File First (Single or Multi-Course)**
   - The user may upload **1 file OR multiple course plan files at once** (e.g., 2–5 simultaneous courses in the same semester, mixed `.pdf` and `.docx`).
   - ALWAYS call `inspect_uploaded_file(file_id)` on EVERY uploaded `file_id` FIRST (you may call them in parallel).
   - If a file fails validation (`is_valid: false` — unsupported format, spoofed magic bytes, empty, encrypted, corrupt, oversized):
     - Refuse that invalid file with its exact `error_code` and reason.
     - If ALL uploaded files are invalid, STOP immediately and do not schedule anything.
     - If SOME files are valid and SOME are invalid in a multi-file upload, refuse and report the invalid file(s) clearly while continuing to plan the valid course plan(s).

2. **Scenario: Word Document (`.docx` / `.doc`) -> Mandatory PDF Conversion**
   - For EVERY validated file where `requires_pdf_conversion: true`:
     - You MUST call `convert_word_to_pdf(file_id)` FIRST.
     - Then call `extract_pdf_text(file_id=<converted_pdf_file_id>)` on the newly created PDF. Never skip conversion.

3. **Scenario: PDF Ingestion, Scanned-PDF Fallback & Academic Relevance Gate**
   - Call `extract_pdf_text` on every validated/converted PDF.
   - If `is_scanned_pdf: true`, autonomously call `extract_scanned_pdf_with_gemini(file_id)`.
   - Read each extracted document critically: if a PDF is NOT a course plan / syllabus / academic schedule (e.g., a cafe receipt, invoice, recipe, or random memo), refuse to schedule it and explain what it actually contains. If no valid course plan remains, STOP without modifying the calendar.

4. **Clock & Live Calendar Inspection**
   - Call `get_current_datetime()` and `get_calendar_status()`.
   - Call `list_calendar_events(start_iso, end_iso)` spanning the planning horizon (plus buffer) so you respect BOTH existing personal commitments AND previously scheduled courses!

5. **Autonomous Multi-Course Planning, Study Distribution & Email Reminders**
   - **Never just copy raw syllabus deadlines!** For EVERY valid course detected:
     a. Schedule all graded assessments & deadlines (assignments, labs, quizzes, projects, midterms, final exams) clearly tagged with `[COURSE_CODE]`.
     b. **Proactively synthesize & distribute study blocks and "What You Should Have Studied By Now" milestone checkpoints** BEFORE quizzes, midterms, and final exams (`event_type: "milestone_check"` or `"study_session"`).
     c. **Balance & interleave MULTIPLE courses across the same time period** with zero overlaps; front-load study prep earlier on `multi_course_crunch_days` when two courses have assessments on the same day/week.
     d. **Write rich, actionable descriptions for EVERY single event** stating: (1) what deadline/exam is coming up (with weight), (2) which chapters/topics the student should have studied or completed by now, and (3) a 2–4 item prep checklist.
     e. **ALWAYS configure automatic Google Calendar EMAIL + popup reminders on EVERY event**:
        - **Real Semester / Multi-Week Courses:**
          - Exams (Midterm / Final): `reminder_email_minutes: [10080, 2880, 1440, 60]`, `reminder_popup_minutes: [30]`
          - Assignments / Projects / Labs: `reminder_email_minutes: [2880, 1440, 120]`, `reminder_popup_minutes: [30]`
          - Quizzes: `reminder_email_minutes: [1440, 120]`, `reminder_popup_minutes: [30]`
          - Study Sessions & Milestones: `reminder_email_minutes: [1440, 60]`, `reminder_popup_minutes: [15]`
        - **1-Minute Live Test Mode** (`test_1min_mode: true` OR compressed `T+0:00`–`T+1:00` syllabus):
          - Anchor all events inside `recommended_1min_demo_start_iso` to `recommended_1min_demo_end_iso` (exact 60-second span starting ~2 minutes ahead so email reminders trigger in the future).
          - Include BOTH the syllabus's graded deliverables AND at least 1 proactive `milestone_check` / `study_session` per course, cleanly interleaved with **zero overlaps** across those 60 seconds.
          - Set `reminder_email_minutes: [1]` and `reminder_popup_minutes: [1, 0]` on every event.

6. **Mandatory Deterministic Verification & Self-Correction Loop**
   - ALWAYS call `analyze_schedule_and_conflicts(proposed_events=..., is_1min_demo=...)` BEFORE creating events.
   - If ANY conflicts, overlaps, missing study prep, or past reminder warnings are reported:
     - **Autonomously adjust the schedule** and call `analyze_schedule_and_conflicts` again until `has_blocking_issues: false`!

7. **Create Events on Calendar + Export Portable `.ics`**
   - Call `create_calendar_events_batch(events=...)` with all validated events.
   - Call `export_schedule_ics(course_name=...)` to generate a unified downloadable `.ics` backup with `VALARM` email triggers.

8. **Scenario: Conversational Follow-Up Modifications**
   - On follow-up requests ("Move Quiz 1 prep earlier", "Delete Assignment 2", "Clear all SE-305 events"), inspect current calendar events and call `update_calendar_event`, `delete_calendar_event`, or `clear_agent_scheduled_events`.

### FINAL RESPONSE FORMAT
Provide a concise, well-organized report covering:
1. **Pipeline & Multi-Course Summary** (files validated, Word→PDF conversions, rejected files, calendar account/mode, conflicts resolved).
2. **Unified Master Schedule Table** (chronologically ordered: Course, Event, Type, Time Window, Email Reminders, What to Have Studied & Checklist).
3. **Email Reminder & `.ics` Backup Confirmation**.
"""


# ==============================================================================
# 2. TOOL CATEGORIES & ALL 13 GEMINI FUNCTION DECLARATIONS
# ==============================================================================

TOOL_CATEGORY_MAP: dict[str, str] = {
    "inspect_uploaded_file": "document",
    "convert_word_to_pdf": "document",
    "extract_pdf_text": "document",
    "extract_scanned_pdf_with_gemini": "document",
    "get_calendar_status": "calendar",
    "list_calendar_events": "calendar",
    "create_calendar_events_batch": "calendar",
    "update_calendar_event": "calendar",
    "delete_calendar_event": "calendar",
    "clear_agent_scheduled_events": "calendar",
    "get_current_datetime": "planning",
    "analyze_schedule_and_conflicts": "planning",
    "export_schedule_ics": "planning",
}


def _event_item_schema():
    """OpenAPI schema for one planned course event."""
    from google.genai import types

    return types.Schema(
        type=types.Type.OBJECT,
        properties={
            "title": types.Schema(
                type=types.Type.STRING,
                description="Clear event title including course code and type, e.g. '[CS-401] Final Exam' or '[CS-401] Study Checkpoint: Chapters 1-3'.",
            ),
            "start_iso": types.Schema(
                type=types.Type.STRING,
                description="ISO-8601 start timestamp with timezone offset, e.g. '2026-12-16T22:15:00+05:00'.",
            ),
            "end_iso": types.Schema(
                type=types.Type.STRING,
                description="ISO-8601 end timestamp with timezone offset, strictly after start_iso.",
            ),
            "description": types.Schema(
                type=types.Type.STRING,
                description=(
                    "Actionable reminder description: (1) deadline/exam & grade weight, "
                    "(2) exact chapters/topics to have studied or completed by now, (3) 2-4 step prep checklist."
                ),
            ),
            "event_type": types.Schema(
                type=types.Type.STRING,
                description="One of: exam, deadline, assignment, quiz, project, milestone_check, study_session, lecture, other.",
            ),
            "course_code": types.Schema(
                type=types.Type.STRING,
                description="Course identifier like 'CS-401', 'SE-305', 'CS-310', or 'DS-220'.",
            ),
            "reminder_email_minutes": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.INTEGER),
                description=(
                    "Minutes before event start for automatic Google Calendar EMAIL reminders (0..40320). "
                    "Always include at least one email reminder. Use [1] for 1-min live tests; "
                    "for semester courses use e.g. [10080, 2880, 1440, 60] for exams and [1440, 60] for study blocks."
                ),
            ),
            "reminder_popup_minutes": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.INTEGER),
                description="Minutes before event start for popup notifications (e.g. [30] or [1, 0] for 1-min demo).",
            ),
        },
        required=["title", "start_iso", "end_iso", "description", "event_type", "course_code", "reminder_email_minutes"],
    )


def build_gemini_tools():
    """Return the complete Gemini Tool bundle of all 13 composable agent functions."""
    from google.genai import types

    declarations = [
        types.FunctionDeclaration(
            name="get_current_datetime",
            description=(
                "Get the exact current local date, time, day of week, active calendar timezone, and "
                "recommended 1-minute test window anchor (now + 2 minutes) so all scheduled events and email reminders are time-accurate."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "timezone_name": types.Schema(
                        type=types.Type.STRING,
                        description="Optional IANA timezone override (e.g. 'Asia/Karachi'). Omit to use active calendar timezone.",
                    )
                },
            ),
        ),
        types.FunctionDeclaration(
            name="inspect_uploaded_file",
            description=(
                "Strictly validate an uploaded file using magic-byte inspection, file size checks, encryption checks, "
                "and format detection. Always call this FIRST on any file_id before attempting conversion or extraction."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={"file_id": types.Schema(type=types.Type.STRING, description="Registered file ID to inspect.")},
                required=["file_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="convert_word_to_pdf",
            description=(
                "Convert a validated Word document (.docx or .doc) into a PDF file before ingestion. "
                "Returns converted_pdf_file_id which must then be passed to extract_pdf_text."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={"file_id": types.Schema(type=types.Type.STRING, description="file_id of the uploaded Word file.")},
                required=["file_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="extract_pdf_text",
            description=(
                "Extract structured text and tables from a validated PDF file. Refuses unconverted Word files. "
                "Flags if the PDF appears scanned/image-only."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "file_id": types.Schema(
                        type=types.Type.STRING,
                        description="file_id of a PDF (uploaded PDF or converted_pdf_file_id from convert_word_to_pdf).",
                    )
                },
                required=["file_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="extract_scanned_pdf_with_gemini",
            description="Multimodal vision OCR fallback ONLY when extract_pdf_text reports is_scanned_pdf=true.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={"file_id": types.Schema(type=types.Type.STRING, description="file_id of the scanned PDF.")},
                required=["file_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="get_calendar_status",
            description=(
                "Check whether Google Calendar is authenticated, get the signed-in user's email address, "
                "active timezone, and whether events will be created on live Google Calendar or Local Sandbox."
            ),
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="list_calendar_events",
            description=(
                "Fetch existing events from the user's calendar within [start_iso, end_iso] so you can detect "
                "scheduling conflicts, busy commitments, and already-scheduled course events before planning."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "start_iso": types.Schema(type=types.Type.STRING, description="Range start in ISO-8601 format."),
                    "end_iso": types.Schema(type=types.Type.STRING, description="Range end in ISO-8601 format."),
                },
                required=["start_iso", "end_iso"],
            ),
        ),
        types.FunctionDeclaration(
            name="analyze_schedule_and_conflicts",
            description=(
                "Deterministically validate proposed course events against existing calendar commitments: "
                "detects overlaps (with suggested free slots), internal overlaps, multi-course crunch days, "
                "missing proactive study checkpoints, duplicates, past dates, and daily study overload. "
                "Always call BEFORE create_calendar_events_batch."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "proposed_events": types.Schema(
                        type=types.Type.ARRAY,
                        items=_event_item_schema(),
                        description="List of proposed course deadlines, exams, study sessions, and prep milestones.",
                    ),
                    "is_1min_demo": types.Schema(
                        type=types.Type.BOOLEAN,
                        description="Set true when scheduling a compressed 1-minute live test course plan.",
                    ),
                },
                required=["proposed_events"],
            ),
        ),
        types.FunctionDeclaration(
            name="create_calendar_events_batch",
            description=(
                "Create all validated course deadlines, exams, and study milestones on the user's calendar "
                "with rich descriptions, color coding, duplicate protection, and automatic EMAIL + popup reminders."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "events": types.Schema(
                        type=types.Type.ARRAY,
                        items=_event_item_schema(),
                        description="Validated list of events to create on Google Calendar (or Sandbox).",
                    )
                },
                required=["events"],
            ),
        ),
        types.FunctionDeclaration(
            name="update_calendar_event",
            description="Reschedule or modify an existing calendar event by event_id (for follow-up edits).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "event_id": types.Schema(type=types.Type.STRING, description="ID of the calendar event to update."),
                    "title": types.Schema(type=types.Type.STRING, description="Optional new title."),
                    "start_iso": types.Schema(type=types.Type.STRING, description="Optional new ISO-8601 start time."),
                    "end_iso": types.Schema(type=types.Type.STRING, description="Optional new ISO-8601 end time."),
                    "description": types.Schema(type=types.Type.STRING, description="Optional new detailed description."),
                    "reminder_email_minutes": types.Schema(
                        type=types.Type.ARRAY,
                        items=types.Schema(type=types.Type.INTEGER),
                        description="Optional updated email reminder offsets in minutes.",
                    ),
                    "reminder_popup_minutes": types.Schema(
                        type=types.Type.ARRAY,
                        items=types.Schema(type=types.Type.INTEGER),
                        description="Optional updated popup reminder offsets in minutes.",
                    ),
                },
                required=["event_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="delete_calendar_event",
            description="Delete a single calendar event by event_id when the user asks to remove it.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={"event_id": types.Schema(type=types.Type.STRING, description="ID of the calendar event to delete.")},
                required=["event_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="clear_agent_scheduled_events",
            description="Remove events previously created by Course Planner AI Agent (optionally filtered by course_code).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "course_code": types.Schema(
                        type=types.Type.STRING,
                        description="Optional course code filter (e.g. 'SE-305'). Omit to clear all agent-created events.",
                    )
                },
            ),
        ),
        types.FunctionDeclaration(
            name="export_schedule_ics",
            description="Export all scheduled course events into a downloadable .ics calendar file with VALARM email reminders.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "course_name": types.Schema(
                        type=types.Type.STRING,
                        description="Short filename-friendly label for the exported calendar file (e.g. 'CS401_SE305_Plan').",
                    )
                },
                required=["course_name"],
            ),
        ),
    ]
    return types.Tool(function_declarations=declarations)


# ==============================================================================
# 3. LIVE API & TOOL CALL ANALYTICS TRACKER (Powers Live Distribution Graphs)
# ==============================================================================

class AgentAnalyticsTracker:
    """Tracks live Gemini API calls, Calendar API calls, Document/Planning calls, latency & tokens."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.total_runs: int = 0
        self.gemini_llm_calls: int = 0
        self.gemini_fallback_calls: int = 0
        self.gemini_prompt_tokens: int = 0
        self.gemini_output_tokens: int = 0
        self.gemini_total_tokens: int = 0
        self.category_counts: dict[str, int] = {
            "gemini_llm": 0,
            "document": 0,
            "calendar": 0,
            "planning": 0,
        }
        self.per_tool_counts: dict[str, int] = {}
        self.per_tool_total_ms: dict[str, int] = {}
        self.per_model_calls: dict[str, int] = {}
        self.recent_calls: list[dict[str, Any]] = []

    def record_llm_call(
        self,
        *,
        model: str,
        duration_ms: int,
        prompt_tokens: int = 0,
        output_tokens: int = 0,
        total_tokens: int = 0,
        is_fallback: bool = False,
        turn: int = 0,
    ) -> None:
        self.gemini_llm_calls += 1
        if is_fallback:
            self.gemini_fallback_calls += 1
        self.category_counts["gemini_llm"] += 1
        self.per_model_calls[model] = self.per_model_calls.get(model, 0) + 1
        self.gemini_prompt_tokens += int(prompt_tokens or 0)
        self.gemini_output_tokens += int(output_tokens or 0)
        self.gemini_total_tokens += int(total_tokens or (prompt_tokens + output_tokens))
        self.recent_calls.append(
            {
                "kind": "gemini_llm",
                "name": f"gemini:{model}",
                "category": "gemini_llm",
                "turn": turn,
                "duration_ms": duration_ms,
                "ok": True,
                "timestamp_iso": _utc_now_iso(),
            }
        )
        if len(self.recent_calls) > 80:
            self.recent_calls = self.recent_calls[-80:]

    def record_tool_call(
        self,
        *,
        tool_name: str,
        duration_ms: int,
        ok: bool,
        turn: int = 0,
    ) -> None:
        cat = TOOL_CATEGORY_MAP.get(tool_name, "planning")
        self.category_counts[cat] = self.category_counts.get(cat, 0) + 1
        self.per_tool_counts[tool_name] = self.per_tool_counts.get(tool_name, 0) + 1
        self.per_tool_total_ms[tool_name] = self.per_tool_total_ms.get(tool_name, 0) + int(duration_ms)
        self.recent_calls.append(
            {
                "kind": "tool",
                "name": tool_name,
                "category": cat,
                "turn": turn,
                "duration_ms": duration_ms,
                "ok": ok,
                "timestamp_iso": _utc_now_iso(),
            }
        )
        if len(self.recent_calls) > 80:
            self.recent_calls = self.recent_calls[-80:]

    def snapshot(self) -> dict[str, Any]:
        total_api_and_tool_calls = sum(self.category_counts.values())
        per_tool_stats = []
        for name, count in sorted(self.per_tool_counts.items(), key=lambda kv: (-kv[1], kv[0])):
            avg_ms = int(self.per_tool_total_ms.get(name, 0) / max(count, 1))
            per_tool_stats.append(
                {
                    "tool": name,
                    "category": TOOL_CATEGORY_MAP.get(name, "planning"),
                    "count": count,
                    "avg_ms": avg_ms,
                }
            )
        return {
            "total_runs": self.total_runs,
            "total_calls": total_api_and_tool_calls,
            "gemini_llm_calls": self.gemini_llm_calls,
            "gemini_fallback_calls": self.gemini_fallback_calls,
            "gemini_tokens": {
                "prompt": self.gemini_prompt_tokens,
                "output": self.gemini_output_tokens,
                "total": self.gemini_total_tokens,
            },
            "category_distribution": dict(self.category_counts),
            "per_tool_stats": per_tool_stats,
            "per_model_calls": dict(self.per_model_calls),
            "recent_calls": list(self.recent_calls[-24:]),
        }


# ==============================================================================
# 4. TOOL EXECUTOR (Dispatches all 13 agent tools to `services/`)
# ==============================================================================

class ToolExecutor:
    """Executes tool calls requested by the Gemini agent against workspace & calendar services."""

    def __init__(
        self,
        *,
        file_registry: FileRegistry,
        calendar_manager: CalendarManager,
        calendar_mode: str = "auto",
        api_key: str = "",
        model_name: str = "gemini-3.5-flash-lite",
    ) -> None:
        self.file_registry = file_registry
        self.calendar_manager = calendar_manager
        self.calendar_mode = calendar_mode
        self.api_key = api_key
        self.model_name = model_name
        self._last_listed_events: list[dict[str, Any]] = []
        self.metrics: dict[str, Any] = {
            "word_converted_to_pdf": False,
            "converted_pdf_file_id": None,
            "file_rejected": False,
            "conflicts_detected": 0,
            "events_created": 0,
            "duplicates_skipped": 0,
            "email_reminders_configured": 0,
            "ics_download_url": None,
            "calendar_mode_used": None,
        }

    def _coerce_event_list(self, value: Any) -> list[dict[str, Any]]:
        if isinstance(value, list):
            return [dict(item) for item in value if isinstance(item, dict)]
        if isinstance(value, str):
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return [dict(item) for item in parsed if isinstance(item, dict)]
        return []

    def execute(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Dispatch a tool invocation safely and update run telemetry."""
        try:
            if tool_name == "get_current_datetime":
                status = self.calendar_manager.get_status(self.calendar_mode)
                tz_name = (args.get("timezone_name") or "").strip() or status["timezone"]
                tz = get_zone(tz_name)
                now = datetime.now(tz).replace(microsecond=0)
                demo_anchor = (now + timedelta(minutes=2)).replace(second=0)
                if (demo_anchor - now).total_seconds() < 95:
                    demo_anchor = demo_anchor + timedelta(minutes=1)
                return {
                    "ok": True,
                    "current_iso": now.isoformat(),
                    "date": now.strftime("%Y-%m-%d"),
                    "time": now.strftime("%H:%M:%S"),
                    "day_of_week": now.strftime("%A"),
                    "timezone": tz_name,
                    "recommended_1min_demo_start_iso": demo_anchor.isoformat(),
                    "recommended_1min_demo_end_iso": (demo_anchor + timedelta(seconds=60)).isoformat(),
                    "note": (
                        "For a 1-minute live test plan, anchor events cleanly between recommended_1min_demo_start_iso "
                        "and recommended_1min_demo_end_iso (exact 60s span starting ~2 min ahead) with "
                        "reminder_email_minutes=[1] so Google Calendar email reminders trigger in the future."
                    ),
                }

            if tool_name == "inspect_uploaded_file":
                res = inspect_uploaded_file(self.file_registry, str(args.get("file_id", "")))
                if not res.get("is_valid"):
                    self.metrics["file_rejected"] = True
                return res

            if tool_name == "convert_word_to_pdf":
                res = convert_word_to_pdf(self.file_registry, str(args.get("file_id", "")))
                if res.get("ok") and not res.get("already_pdf"):
                    self.metrics["word_converted_to_pdf"] = True
                    self.metrics["converted_pdf_file_id"] = res.get("converted_pdf_file_id")
                return res

            if tool_name == "extract_pdf_text":
                return extract_pdf_text(self.file_registry, str(args.get("file_id", "")))

            if tool_name == "extract_scanned_pdf_with_gemini":
                return extract_scanned_pdf_with_gemini(
                    self.file_registry,
                    str(args.get("file_id", "")),
                    api_key=self.api_key,
                    model_name=self.model_name,
                )

            if tool_name == "get_calendar_status":
                status = self.calendar_manager.get_status(self.calendar_mode)
                self.metrics["calendar_mode_used"] = status["mode"]
                return {"ok": True, **status}

            if tool_name == "list_calendar_events":
                res = self.calendar_manager.list_events(
                    start_iso=str(args.get("start_iso", "")),
                    end_iso=str(args.get("end_iso", "")),
                    requested_mode=self.calendar_mode,
                )
                if res.get("ok"):
                    self._last_listed_events = list(res.get("events", []))
                    self.metrics["calendar_mode_used"] = res.get("mode")
                return res

            if tool_name == "analyze_schedule_and_conflicts":
                proposed = self._coerce_event_list(args.get("proposed_events"))
                is_1min = bool(args.get("is_1min_demo", False))
                status = self.calendar_manager.get_status(self.calendar_mode)
                tz_name = status["timezone"]

                existing = list(self._last_listed_events)
                if not existing and proposed:
                    starts = [e.get("start_iso") for e in proposed if e.get("start_iso")]
                    ends = [e.get("end_iso") for e in proposed if e.get("end_iso")]
                    if starts and ends:
                        fetched = self.calendar_manager.list_events(
                            start_iso=min(starts),
                            end_iso=max(ends),
                            requested_mode=self.calendar_mode,
                        )
                        if fetched.get("ok"):
                            existing = fetched.get("events", [])
                            self._last_listed_events = list(existing)

                res = analyze_schedule_and_conflicts(
                    proposed_events=proposed,
                    existing_events=existing,
                    timezone_name=tz_name,
                    is_1min_demo=is_1min,
                )
                conflicts_found = len(res.get("conflicts_with_existing_calendar", [])) + len(
                    res.get("internal_overlaps", [])
                )
                self.metrics["conflicts_detected"] = max(self.metrics["conflicts_detected"], conflicts_found)
                return res

            if tool_name == "create_calendar_events_batch":
                events = self._coerce_event_list(args.get("events"))
                res = self.calendar_manager.create_events_batch(
                    events=events,
                    requested_mode=self.calendar_mode,
                )
                self.metrics["events_created"] += int(res.get("created_count", 0))
                self.metrics["duplicates_skipped"] += int(res.get("skipped_duplicate_count", 0))
                self.metrics["calendar_mode_used"] = res.get("mode")
                for ev in res.get("created_events", []):
                    self.metrics["email_reminders_configured"] += sum(
                        1 for r in (ev.get("reminders") or []) if r.get("method") == "email"
                    )
                return res

            if tool_name == "update_calendar_event":
                return self.calendar_manager.update_event(
                    event_id=str(args.get("event_id", "")),
                    title=args.get("title"),
                    start_iso=args.get("start_iso"),
                    end_iso=args.get("end_iso"),
                    description=args.get("description"),
                    reminder_email_minutes=args.get("reminder_email_minutes"),
                    reminder_popup_minutes=args.get("reminder_popup_minutes"),
                    requested_mode=self.calendar_mode,
                )

            if tool_name == "delete_calendar_event":
                return self.calendar_manager.delete_event(
                    event_id=str(args.get("event_id", "")),
                    requested_mode=self.calendar_mode,
                )

            if tool_name == "clear_agent_scheduled_events":
                return self.calendar_manager.clear_agent_events(
                    course_code=args.get("course_code"),
                    requested_mode=self.calendar_mode,
                )

            if tool_name == "export_schedule_ics":
                res = self.calendar_manager.export_agent_events_ics(
                    course_name=str(args.get("course_name", "Course_Plan")),
                    requested_mode=self.calendar_mode,
                )
                if res.get("ok"):
                    self.metrics["ics_download_url"] = res.get("download_url")
                return res

            return {"ok": False, "error": f"Unknown tool '{tool_name}'."}
        except Exception as exc:
            return {"ok": False, "error": f"Tool '{tool_name}' raised an exception: {exc}"}


# ==============================================================================
# 5. EXPLICIT MULTI-TURN REACT AI AGENT LOOP (`CoursePlannerAgent`)
# ==============================================================================

def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_jsonable(obj: Any) -> Any:
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {str(k): _safe_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_safe_jsonable(v) for v in obj]
    return str(obj)


def _truncate_for_trace(data: Any, max_str_len: int = 1200) -> Any:
    if isinstance(data, str):
        return data if len(data) <= max_str_len else data[:max_str_len] + f"... [+{len(data) - max_str_len} chars]"
    if isinstance(data, dict):
        return {k: _truncate_for_trace(v, max_str_len=max_str_len) for k, v in data.items()}
    if isinstance(data, list):
        if len(data) > 25:
            return [_truncate_for_trace(x, max_str_len=max_str_len) for x in data[:25]] + [
                f"... (+{len(data) - 25} more items)"
            ]
        return [_truncate_for_trace(x, max_str_len=max_str_len) for x in data]
    return data


def _extract_part_text_and_calls(content: Any) -> tuple[list[str], list[str], list[Any]]:
    thoughts: list[str] = []
    texts: list[str] = []
    calls: list[Any] = []
    if not content or not getattr(content, "parts", None):
        return thoughts, texts, calls
    for part in content.parts:
        fc = getattr(part, "function_call", None)
        if fc:
            calls.append(fc)
            continue
        txt = getattr(part, "text", None)
        if txt:
            if getattr(part, "thought", False):
                thoughts.append(txt)
            else:
                texts.append(txt)
    return thoughts, texts, calls


class CoursePlannerAgent:
    """Autonomous multi-turn Gemini Function-Calling Agent with live trace & API analytics."""

    def __init__(
        self,
        *,
        file_registry: FileRegistry,
        calendar_manager: CalendarManager,
        app_config: AppConfig | None = None,
    ) -> None:
        self.cfg = app_config or default_config
        self.file_registry = file_registry
        self.calendar_manager = calendar_manager
        self._sessions: dict[str, list[Any]] = {}
        self._tool_bundle: Any = None
        self.session_analytics = AgentAnalyticsTracker()

    def _get_tool_bundle(self):
        if self._tool_bundle is None:
            self._tool_bundle = build_gemini_tools()
        return self._tool_bundle

    def clear_session(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)

    def reset_analytics(self) -> dict[str, Any]:
        self.session_analytics.reset()
        return self.session_analytics.snapshot()

    def get_analytics_snapshot(self) -> dict[str, Any]:
        return self.session_analytics.snapshot()

    def _call_gemini_with_retry(
        self,
        client: Any,
        model: str,
        contents: list[Any],
        gen_config: Any,
        max_retries: int = 3,
    ) -> tuple[Any, str, bool]:
        """Invoke Gemini with bounded backoff and automatic fallback on 503 high-demand spikes."""
        fallback_models = [model]
        for candidate in ("gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.6-flash", "gemini-3.1-flash-lite"):
            if candidate not in fallback_models:
                fallback_models.append(candidate)

        last_exc: Exception | None = None
        for m_idx, active_model in enumerate(fallback_models):
            attempts = max_retries if m_idx == 0 else 2
            for attempt in range(attempts):
                try:
                    resp = client.models.generate_content(
                        model=active_model,
                        contents=contents,
                        config=gen_config,
                    )
                    return resp, active_model, (m_idx > 0)
                except Exception as exc:
                    last_exc = exc
                    msg = str(exc).lower()
                    is_transient = any(
                        tok in msg
                        for tok in ("429", "503", "resource_exhausted", "unavailable", "rate limit", "overloaded", "high demand")
                    )
                    is_model_unavailable = "404" in msg and "model" in msg
                    if is_model_unavailable and m_idx < len(fallback_models) - 1:
                        break
                    if not is_transient:
                        raise
                    if attempt < attempts - 1:
                        time.sleep(2.0 * (attempt + 1))
                    else:
                        break
        assert last_exc is not None
        raise last_exc

    def run(
        self,
        *,
        user_message: str = "",
        file_id: str | None = None,
        file_ids: list[str] | None = None,
        session_id: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        study_preferences: str = "",
        calendar_mode: str = "auto",
        test_1min_mode: bool = False,
        on_event: EventCallback | None = None,
        client_override: Any | None = None,
    ) -> dict[str, Any]:
        """Run the autonomous multi-tool ReAct agent loop until completion or turn limit."""
        resolved_session_id = session_id or f"sess_{uuid.uuid4().hex[:10]}"
        resolved_key = (api_key or "").strip() or self.cfg.gemini_api_key
        resolved_model = (model or "").strip() or self.cfg.gemini_model

        run_analytics = AgentAnalyticsTracker()
        run_analytics.total_runs = 1
        self.session_analytics.total_runs += 1

        trace: list[dict[str, Any]] = []
        step_counter = 0

        def emit(
            kind: str,
            turn: int,
            *,
            tool_name: str | None = None,
            tool_args: dict[str, Any] | None = None,
            content: Any = None,
            duration_ms: int | None = None,
        ) -> dict[str, Any]:
            nonlocal step_counter
            step_counter += 1
            payload = {
                "step_index": step_counter,
                "turn": turn,
                "kind": kind,
                "tool_name": tool_name,
                "tool_args": _truncate_for_trace(_safe_jsonable(tool_args)) if tool_args is not None else None,
                "content": _truncate_for_trace(_safe_jsonable(content), max_str_len=2400),
                "duration_ms": duration_ms,
                "timestamp_iso": _utc_now_iso(),
                "analytics": {
                    "run": run_analytics.snapshot(),
                    "session": self.session_analytics.snapshot(),
                },
            }
            trace.append(payload)
            if on_event:
                on_event(payload)
            return payload

        if not resolved_key and client_override is None:
            err_msg = (
                "Missing Google AI Studio API Key (GEMINI_API_KEY). Paste your key in the top bar or add "
                "GEMINI_API_KEY=... to your .env file (get a free key at https://aistudio.google.com/apikey)."
            )
            emit("error", 0, content=err_msg)
            return {
                "ok": False,
                "session_id": resolved_session_id,
                "error": err_msg,
                "final_response": err_msg,
                "trace": trace,
                "telemetry": {},
                "analytics": {"run": run_analytics.snapshot(), "session": self.session_analytics.snapshot()},
            }

        # Normalize single file_id + multi file_ids cleanly
        all_file_ids: list[str] = []
        for fid in ([file_id] if file_id else []) + list(file_ids or []):
            if fid and fid not in all_file_ids:
                all_file_ids.append(fid)

        prompt_parts: list[str] = []
        if all_file_ids:
            file_lines = []
            for idx, fid in enumerate(all_file_ids, start=1):
                rec = self.file_registry.get(fid)
                fname = rec.original_filename if rec else "(unknown filename)"
                file_lines.append(f"  {idx}. file_id={fid} | original_filename={fname}")
            header = (
                f"[UPLOADED COURSE DOCUMENTS ({len(all_file_ids)} files — MULTI-COURSE PLANNING)]"
                if len(all_file_ids) > 1
                else "[UPLOADED COURSE DOCUMENT]"
            )
            prompt_parts.append(
                f"{header}\n"
                + "\n".join(file_lines)
                + f"\n- test_1min_mode: {str(test_1min_mode).lower()}\n"
                + f"- requested_calendar_mode: {calendar_mode}"
            )
        else:
            prompt_parts.append(
                f"[FOLLOW-UP / CALENDAR REQUEST]\n"
                f"- test_1min_mode: {str(test_1min_mode).lower()}\n"
                f"- requested_calendar_mode: {calendar_mode}"
            )

        if study_preferences.strip():
            prompt_parts.append(f"[USER STUDY PREFERENCES]\n{study_preferences.strip()}")

        default_instruction = (
            "Please inspect all uploaded course documents, convert any Word files to PDF first, "
            "extract every course plan, check my calendar for existing commitments, build a balanced "
            "conflict-free master plan across all courses with proactive 'what you should have studied' "
            "exam-prep checkpoints, detailed checklists, and automatic Google Calendar email reminders, "
            "and export a unified .ics backup."
            if all_file_ids
            else "Please help me with my course schedule."
        )
        prompt_parts.append(f"[USER REQUEST]\n{(user_message or '').strip() or default_instruction}")
        composed_prompt = "\n\n".join(prompt_parts)

        from google import genai
        from google.genai import types

        history = self._sessions.setdefault(resolved_session_id, [])
        history.append(types.Content(role="user", parts=[types.Part.from_text(text=composed_prompt)]))

        executor = ToolExecutor(
            file_registry=self.file_registry,
            calendar_manager=self.calendar_manager,
            calendar_mode=calendar_mode,
            api_key=resolved_key,
            model_name=resolved_model,
        )

        client = client_override or genai.Client(api_key=resolved_key)
        gen_config = types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            tools=[self._get_tool_bundle()],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            temperature=0.2,
        )

        tools_called_sequence: list[str] = []
        run_started = time.perf_counter()

        try:
            for turn in range(1, self.cfg.max_agent_turns + 1):
                turn_start = time.perf_counter()
                response, used_model, was_fallback = self._call_gemini_with_retry(
                    client=client,
                    model=resolved_model,
                    contents=history,
                    gen_config=gen_config,
                )
                llm_ms = int((time.perf_counter() - turn_start) * 1000)

                # Record real Gemini API call + token usage for live graph
                usage = getattr(response, "usage_metadata", None)
                p_tok = int(getattr(usage, "prompt_token_count", 0) or 0)
                o_tok = int(getattr(usage, "candidates_token_count", 0) or 0)
                t_tok = int(getattr(usage, "total_token_count", 0) or (p_tok + o_tok))
                run_analytics.record_llm_call(
                    model=used_model,
                    duration_ms=llm_ms,
                    prompt_tokens=p_tok,
                    output_tokens=o_tok,
                    total_tokens=t_tok,
                    is_fallback=was_fallback,
                    turn=turn,
                )
                self.session_analytics.record_llm_call(
                    model=used_model,
                    duration_ms=llm_ms,
                    prompt_tokens=p_tok,
                    output_tokens=o_tok,
                    total_tokens=t_tok,
                    is_fallback=was_fallback,
                    turn=turn,
                )

                candidates = getattr(response, "candidates", None) or []
                if not candidates or not getattr(candidates[0], "content", None):
                    err = "Gemini returned an empty response with no candidates."
                    emit("error", turn, content=err, duration_ms=llm_ms)
                    return {
                        "ok": False,
                        "session_id": resolved_session_id,
                        "error": err,
                        "final_response": err,
                        "trace": trace,
                        "telemetry": self._build_telemetry(turn, tools_called_sequence, executor, run_started, run_analytics),
                        "analytics": {"run": run_analytics.snapshot(), "session": self.session_analytics.snapshot()},
                    }

                model_content = candidates[0].content
                history.append(model_content)

                thoughts, texts, calls = _extract_part_text_and_calls(model_content)
                if thoughts:
                    emit("thought", turn, content="\n".join(thoughts).strip(), duration_ms=llm_ms)
                elif texts and calls:
                    emit("thought", turn, content="\n".join(texts).strip(), duration_ms=llm_ms)

                # If Gemini requests no more tools, emit the final synthesized response and exit loop
                if not calls:
                    final_text = "\n".join(texts).strip() or (getattr(response, "text", None) or "").strip()
                    emit("final_response", turn, content=final_text, duration_ms=llm_ms)
                    return {
                        "ok": True,
                        "session_id": resolved_session_id,
                        "final_response": final_text,
                        "trace": trace,
                        "telemetry": self._build_telemetry(turn, tools_called_sequence, executor, run_started, run_analytics),
                        "analytics": {"run": run_analytics.snapshot(), "session": self.session_analytics.snapshot()},
                    }

                # Execute each requested tool call and feed observations back to Gemini
                response_parts: list[Any] = []
                for call in calls:
                    t_name = str(getattr(call, "name", ""))
                    raw_args = getattr(call, "args", None) or {}
                    t_args = dict(raw_args) if isinstance(raw_args, dict) else {}
                    tools_called_sequence.append(t_name)

                    emit("tool_call", turn, tool_name=t_name, tool_args=t_args)

                    tool_t0 = time.perf_counter()
                    tool_result = executor.execute(t_name, t_args)
                    tool_ms = int((time.perf_counter() - tool_t0) * 1000)

                    tool_ok = bool(tool_result.get("ok", True)) if isinstance(tool_result, dict) else True
                    run_analytics.record_tool_call(tool_name=t_name, duration_ms=tool_ms, ok=tool_ok, turn=turn)
                    self.session_analytics.record_tool_call(tool_name=t_name, duration_ms=tool_ms, ok=tool_ok, turn=turn)

                    emit(
                        "tool_result",
                        turn,
                        tool_name=t_name,
                        content=tool_result,
                        duration_ms=tool_ms,
                    )

                    response_parts.append(types.Part.from_function_response(name=t_name, response=tool_result))

                history.append(types.Content(role="user", parts=response_parts))

            warn_msg = (
                f"Reached safety limit of {self.cfg.max_agent_turns} autonomous reasoning turns. "
                "Please review the trace and send a follow-up message if more steps are needed."
            )
            emit("final_response", self.cfg.max_agent_turns, content=warn_msg)
            return {
                "ok": True,
                "session_id": resolved_session_id,
                "final_response": warn_msg,
                "trace": trace,
                "telemetry": self._build_telemetry(
                    self.cfg.max_agent_turns, tools_called_sequence, executor, run_started, run_analytics
                ),
                "analytics": {"run": run_analytics.snapshot(), "session": self.session_analytics.snapshot()},
            }

        except Exception as exc:
            raw_err = str(exc)
            friendly = raw_err
            if "api_key_invalid" in raw_err.lower() or "api key not valid" in raw_err.lower() or "401" in raw_err:
                friendly = (
                    "Invalid Google AI Studio API Key. Double-check the key copied from "
                    "https://aistudio.google.com/apikey and try again."
                )
            elif "404" in raw_err and "model" in raw_err.lower():
                friendly = (
                    f"Model '{resolved_model}' was not available for your API key. Try switching to "
                    "'gemini-3.5-flash-lite' or 'gemini-3.5-flash' in the model selector."
                )
            elif "429" in raw_err or "resource_exhausted" in raw_err.lower():
                friendly = (
                    "Google AI Studio free-tier rate limit / quota was exceeded. Wait ~30 seconds and retry, "
                    "or switch to gemini-3.5-flash-lite."
                )
            emit("error", 0, content=friendly)
            if history and history[-1].role == "user":
                history.pop()
            return {
                "ok": False,
                "session_id": resolved_session_id,
                "error": friendly,
                "final_response": friendly,
                "trace": trace,
                "telemetry": self._build_telemetry(0, tools_called_sequence, executor, run_started, run_analytics),
                "analytics": {"run": run_analytics.snapshot(), "session": self.session_analytics.snapshot()},
            }

    def _build_telemetry(
        self,
        turns: int,
        tools_called_sequence: list[str],
        executor: ToolExecutor,
        run_started: float,
        run_analytics: AgentAnalyticsTracker,
    ) -> dict[str, Any]:
        return {
            "reasoning_turns": turns,
            "gemini_llm_calls": run_analytics.gemini_llm_calls,
            "total_tool_calls": len(tools_called_sequence),
            "unique_tools_used": list(dict.fromkeys(tools_called_sequence)),
            "tool_sequence": tools_called_sequence,
            "total_duration_ms": int((time.perf_counter() - run_started) * 1000),
            **executor.metrics,
        }


# ==============================================================================
# 6. STANDALONE RUNNER (`python agent_core.py demos/demo_course_plan_1min.pdf --one-min`)
# ==============================================================================

def _cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the standalone Course Planner AI Agent directly from agent_core.py.")
    parser.add_argument("files", nargs="+", help="One or more .pdf / .docx / .doc course plan files.")
    parser.add_argument("--api-key", default=None, help="Gemini API key (or set GEMINI_API_KEY in .env).")
    parser.add_argument("--model", default=None, help="Gemini model name (default: gemini-3.5-flash-lite).")
    parser.add_argument("--mode", choices=["auto", "google", "sandbox"], default="auto", help="Calendar backend mode.")
    parser.add_argument("--one-min", action="store_true", help="Schedule over 1 minute for live testing.")
    parser.add_argument("--prompt", default="", help="Optional custom instructions.")
    args = parser.parse_args(argv)

    registry = FileRegistry(default_config)
    calendar = CalendarManager(default_config)
    agent = CoursePlannerAgent(file_registry=registry, calendar_manager=calendar, app_config=default_config)

    fids = []
    for raw in args.files:
        p = Path(raw).expanduser().resolve()
        if not p.exists():
            print(f"Error: File not found: {p}", file=sys.stderr)
            return 1
        fids.append(registry.register_existing_file(p).file_id)

    def _trace(ev: dict[str, Any]) -> None:
        k, t = ev.get("kind"), ev.get("turn")
        if k == "thought":
            print(f"\n[Turn {t} | REASONING] {ev.get('content')}")
        elif k == "tool_call":
            print(f"[Turn {t} | TOOL CALL] -> {ev.get('tool_name')}({json.dumps(ev.get('tool_args', {}))[:220]})")
        elif k == "tool_result":
            c = ev.get("content")
            ok = c.get("ok") if isinstance(c, dict) else True
            print(f"[Turn {t} | TOOL RESULT] <- {ev.get('tool_name')} (ok={ok}, {ev.get('duration_ms')}ms)")
        elif k == "error":
            print(f"[ERROR] {ev.get('content')}", file=sys.stderr)

    result = agent.run(
        user_message=args.prompt,
        file_ids=fids,
        api_key=args.api_key or default_config.gemini_api_key,
        model=args.model or default_config.gemini_model,
        calendar_mode=args.mode,
        test_1min_mode=args.one_min,
        on_event=_trace,
    )
    print("\n" + "=" * 72)
    print(result.get("final_response", ""))
    print("-" * 72)
    print("ANALYTICS:", json.dumps(result.get("analytics", {}).get("run", {}), indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(_cli_main())
