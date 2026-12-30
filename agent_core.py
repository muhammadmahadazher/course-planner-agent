from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

# make sure repo root is importable if someone runs python agent_core.py directly
_ROOT_DIR = Path(__file__).resolve().parent
if str(_ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(_ROOT_DIR))

# backend helpers live in services/ so all agent prompt, tools, and loop logic stay in this single file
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

# optional callback used by the web server to stream live trace updates over sse
EventCallback = Callable[[dict[str, Any]], None]


# system instructions sent to gemini on every turn so it knows the full workflow and when to pick each tool
SYSTEM_PROMPT = """You are Course Planner AI, an agent that helps students turn course syllabi into an organized Google Calendar study schedule with reminders.

Keep in mind that normal university syllabi only list course topics, lectures, assignments, quizzes, projects, and exam dates. They will not mention email reminders, study sessions, or file conversion — figuring all of that out is your job.

Always use your tools to inspect files and calendar data instead of guessing. Follow this flow depending on the situation:

1. Check every uploaded file first
- The user might upload one file or several course plans together (a mix of .pdf and .docx).
- Always run inspect_uploaded_file(file_id) on every uploaded file before doing anything else.
- If a file is invalid (wrong format, spoofed extension, empty, encrypted, corrupted, or too big), reject it and tell the user the exact error code and reason.
- If all files are invalid, stop and don't touch the calendar. If only some are invalid in a multi-file upload, mention the rejected ones and continue planning the valid ones.

2. Convert Word files to PDF before reading
- Whenever inspect_uploaded_file says requires_pdf_conversion is true (.docx or .doc), call convert_word_to_pdf(file_id) first, then call extract_pdf_text on the converted_pdf_file_id it returns. Never try to extract directly from a Word file.

3. Extract text and check if it's actually a course plan
- Call extract_pdf_text on each valid/converted PDF.
- If it reports is_scanned_pdf=true, call extract_scanned_pdf_with_gemini(file_id) to read the scanned pages.
- Read the text carefully. If the document is not a syllabus or course schedule (for example a receipt, recipe, invoice, or random note), refuse to schedule it and explain what it actually is. If no valid syllabus is left, stop without adding calendar events.

4. Check current time and existing calendar events
- Call get_current_datetime() and get_calendar_status().
- Call list_calendar_events(start_iso, end_iso) across the planned window (with some buffer) so you don't overlap personal commitments or courses that were already scheduled earlier.

5. Build the actual study plan, descriptions, and email reminders
- Don't just dump raw deadlines onto the calendar. For each valid course:
  - Schedule all graded deadlines and exams (assignments, labs, quizzes, projects, midterms, finals) with the course code from the syllabus in the title (e.g. [COURSE-101]).
  - Create proactive study sessions and "what you should have studied by now" checkpoints (event_type: milestone_check or study_session) ahead of quizzes, midterms, and finals.
  - When multiple courses are uploaded for the same period, interleave them cleanly with zero overlaps. If two courses have assessments on the same day or week (multi_course_crunch_days), move prep blocks earlier and prioritize heavier-weight exams.
  - Write useful descriptions on every event: mention the deadline or exam (and weight if available), what chapters or topics the student should have covered by then, and a quick 2-4 point checklist.
  - Always set email and popup reminders on every event:
    - For a regular semester:
      - exams: reminder_email_minutes [10080, 2880, 1440, 60], popup [30]
      - assignments/projects/labs: reminder_email_minutes [2880, 1440, 120], popup [30]
      - quizzes: reminder_email_minutes [1440, 120], popup [30]
      - study sessions / checkpoints: reminder_email_minutes [1440, 60], popup [15]
    - For 1-minute test mode (when test_1min_mode is true or the syllabus runs T+0:00 to T+1:00):
      - Fit everything cleanly between recommended_1min_demo_start_iso and recommended_1min_demo_end_iso from get_current_datetime() (a 60-second window starting about 2 minutes ahead so email reminders trigger in the future).
      - Include the graded items plus at least one proactive study checkpoint per course, spaced sequentially with no overlaps inside those 60 seconds.
      - Set reminder_email_minutes to [1] and reminder_popup_minutes to [1, 0].

6. Verify conflicts and fix them before scheduling
- Always call analyze_schedule_and_conflicts(proposed_events=..., is_1min_demo=...) before creating events.
- If it flags overlaps, conflicts with existing events, missing study prep, or past reminders, adjust the times/events and run analyze_schedule_and_conflicts again until has_blocking_issues is false.

7. Schedule events and export .ics
- Call create_calendar_events_batch(events=...) once everything checks out.
- Call export_schedule_ics(course_name=...) so the user gets a downloadable .ics backup with VALARM reminders.

8. Follow-up edits
- If the user asks to move, delete, or clear events later (like "move quiz 1 earlier" or "clear events for one course"), check the calendar and call update_calendar_event, delete_calendar_event, or clear_agent_scheduled_events.

At the end, write a clear summary with:
1. A short pipeline summary (files checked, Word conversions, any rejected files, calendar mode/email, conflicts fixed).
2. A chronological schedule table (Course, Event, Type, Time Window, Email Reminders, What to have studied & checklist).
3. Confirmation of email reminders and the .ics backup link.
"""


# maps each of the 13 tool names to a bucket (document, calendar, planning) for the live call graph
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


# json parameter schema shared by analyze_schedule_and_conflicts and create_calendar_events_batch
# this only tells gemini what fields each event object needs (not hardcoded event data)
def _event_item_schema():
    from google.genai import types

    return types.Schema(
        type=types.Type.OBJECT,
        properties={
            "title": types.Schema(
                type=types.Type.STRING,
                description="Event title prefixed with the course code from the syllabus, e.g. '[COURSE-101] Final Exam' or '[COURSE-101] Study Checkpoint'.",
            ),
            "start_iso": types.Schema(
                type=types.Type.STRING,
                description="ISO-8601 start timestamp with timezone offset (YYYY-MM-DDTHH:MM:SS+HH:MM).",
            ),
            "end_iso": types.Schema(
                type=types.Type.STRING,
                description="ISO-8601 end time with timezone offset, strictly after start_iso.",
            ),
            "description": types.Schema(
                type=types.Type.STRING,
                description="Reminder description covering what is due/coming up, which chapters should be studied by now, and a short prep checklist.",
            ),
            "event_type": types.Schema(
                type=types.Type.STRING,
                description="One of: exam, deadline, assignment, quiz, project, milestone_check, study_session, lecture, other.",
            ),
            "course_code": types.Schema(
                type=types.Type.STRING,
                description="Short course code extracted from the uploaded syllabus.",
            ),
            "reminder_email_minutes": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.INTEGER),
                description="Minutes before start for Google Calendar email reminders (0..40320). Always include at least one.",
            ),
            "reminder_popup_minutes": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.INTEGER),
                description="Minutes before start for popup notifications (e.g. [30] or [1, 0] for 1-min demo).",
            ),
        },
        required=["title", "start_iso", "end_iso", "description", "event_type", "course_code", "reminder_email_minutes"],
    )


# declares all 13 tools exposed to gemini function calling (actual execution happens in tool executor below)
def build_gemini_tools():
    from google.genai import types

    declarations = [
        # tool 1/13 (planning): fetch current date, time, timezone, and 1-min test anchor
        types.FunctionDeclaration(
            name="get_current_datetime",
            description="Get current local date, time, day of week, calendar timezone, and recommended 1-minute demo start/end anchor.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "timezone_name": types.Schema(
                        type=types.Type.STRING,
                        description="Optional IANA timezone override (e.g. 'UTC').",
                    )
                },
            ),
        ),
        # tool 2/13 (document): validate file extension, size, encryption, and real binary header before reading
        types.FunctionDeclaration(
            name="inspect_uploaded_file",
            description="Validate an uploaded file using magic-byte checks, file size, encryption check, and format detection. Always call this first.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={"file_id": types.Schema(type=types.Type.STRING, description="Registered file id to inspect.")},
                required=["file_id"],
            ),
        ),
        # tool 3/13 (document): mandatory word-to-pdf conversion whenever a .docx or .doc syllabus is uploaded
        types.FunctionDeclaration(
            name="convert_word_to_pdf",
            description="Convert a validated .docx or .doc file into a PDF before reading it. Returns converted_pdf_file_id.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={"file_id": types.Schema(type=types.Type.STRING, description="file_id of the uploaded Word file.")},
                required=["file_id"],
            ),
        ),
        # tool 4/13 (document): read text and syllabus tables from a validated or converted pdf
        types.FunctionDeclaration(
            name="extract_pdf_text",
            description="Extract text and tables from a validated PDF file. Refuses unconverted Word files and flags scanned PDFs.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={"file_id": types.Schema(type=types.Type.STRING, description="file_id of a PDF or converted PDF.")},
                required=["file_id"],
            ),
        ),
        # tool 5/13 (document): gemini vision ocr fallback if extract_pdf_text flags a scanned image-only pdf
        types.FunctionDeclaration(
            name="extract_scanned_pdf_with_gemini",
            description="Vision OCR fallback when extract_pdf_text flags is_scanned_pdf=true.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={"file_id": types.Schema(type=types.Type.STRING, description="file_id of the scanned PDF.")},
                required=["file_id"],
            ),
        ),
        # tool 6/13 (calendar): check whether live google calendar oauth or local sandbox mode is active
        types.FunctionDeclaration(
            name="get_calendar_status",
            description="Check if Google Calendar is connected, get the signed-in email, timezone, and active mode (google_calendar or sandbox).",
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        # tool 7/13 (calendar): read existing busy events in the planned date range to avoid double-booking
        types.FunctionDeclaration(
            name="list_calendar_events",
            description="List existing calendar events between start_iso and end_iso to check busy slots and avoid double-booking.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "start_iso": types.Schema(type=types.Type.STRING, description="Range start in ISO-8601 format."),
                    "end_iso": types.Schema(type=types.Type.STRING, description="Range end in ISO-8601 format."),
                },
                required=["start_iso", "end_iso"],
            ),
        ),
        # tool 8/13 (planning): check proposed schedule for overlaps, crunch days, past dates, and missing study prep
        types.FunctionDeclaration(
            name="analyze_schedule_and_conflicts",
            description="Check proposed events for overlaps with existing events, internal overlaps, multi-course crunch days, missing study prep, duplicates, and past dates. Always call before creating events.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "proposed_events": types.Schema(
                        type=types.Type.ARRAY,
                        items=_event_item_schema(),
                        description="List of proposed deadlines, exams, study sessions, and checkpoints.",
                    ),
                    "is_1min_demo": types.Schema(
                        type=types.Type.BOOLEAN,
                        description="Set true when running a 1-minute compressed test schedule.",
                    ),
                },
                required=["proposed_events"],
            ),
        ),
        # tool 9/13 (calendar): write all validated events with checklist descriptions and email/popup reminders
        types.FunctionDeclaration(
            name="create_calendar_events_batch",
            description="Create all validated events on the calendar with descriptions, colors, duplicate checks, and email/popup reminders.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "events": types.Schema(
                        type=types.Type.ARRAY,
                        items=_event_item_schema(),
                        description="Validated list of events to add to Google Calendar or Sandbox.",
                    )
                },
                required=["events"],
            ),
        ),
        # tool 10/13 (calendar): reschedule or edit an existing event when the user sends a follow-up prompt
        types.FunctionDeclaration(
            name="update_calendar_event",
            description="Update or reschedule an existing calendar event by event_id.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "event_id": types.Schema(type=types.Type.STRING, description="ID of the event to update."),
                    "title": types.Schema(type=types.Type.STRING, description="Optional new title."),
                    "start_iso": types.Schema(type=types.Type.STRING, description="Optional new ISO-8601 start time."),
                    "end_iso": types.Schema(type=types.Type.STRING, description="Optional new ISO-8601 end time."),
                    "description": types.Schema(type=types.Type.STRING, description="Optional new description."),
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
        # tool 11/13 (calendar): remove one specific calendar event by id
        types.FunctionDeclaration(
            name="delete_calendar_event",
            description="Delete a single calendar event by event_id.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={"event_id": types.Schema(type=types.Type.STRING, description="ID of the event to delete.")},
                required=["event_id"],
            ),
        ),
        # tool 12/13 (calendar): bulk-remove events previously scheduled by this agent (all or filtered by course)
        types.FunctionDeclaration(
            name="clear_agent_scheduled_events",
            description="Remove events previously scheduled by this agent, optionally filtered by course_code.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "course_code": types.Schema(
                        type=types.Type.STRING,
                        description="Optional course code filter to clear a single course. Omit to clear all agent events.",
                    )
                },
            ),
        ),
        # tool 13/13 (planning): export scheduled events to a downloadable .ics calendar backup with reminders
        types.FunctionDeclaration(
            name="export_schedule_ics",
            description="Export scheduled course events into a downloadable .ics file with VALARM email reminders.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "course_name": types.Schema(
                        type=types.Type.STRING,
                        description="Short label for the exported .ics filename.",
                    )
                },
                required=["course_name"],
            ),
        ),
    ]
    return types.Tool(function_declarations=declarations)


# tracks llm calls, tool calls, latency, and token counts for the live graph
class AgentAnalyticsTracker:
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

    # logs each gemini api call, latency, and token usage for the live call graph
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

    # logs each tool call, category, and latency for the live call graph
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

    # returns a serializable summary snapshot streamed to the frontend charts
    def snapshot(self) -> dict[str, Any]:
        total_calls = sum(self.category_counts.values())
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
            "total_calls": total_calls,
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


# executes whichever tool gemini requested and routes it to services/documents.py, services/scheduler.py, or services/calendar_service.py
class ToolExecutor:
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

    # central tool dispatcher called once per function_call returned by gemini
    def execute(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            # tool 1/13 execution: compute current local time and 1-min test window
            if tool_name == "get_current_datetime":
                status = self.calendar_manager.get_status(self.calendar_mode)
                tz_name = (args.get("timezone_name") or "").strip() or status["timezone"]
                tz = get_zone(tz_name)
                now = datetime.now(tz).replace(microsecond=0)
                # anchor 1-min demo ~2 mins ahead so 1-min email reminders don't land in the past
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
                    "note": "For a 1-minute live test, place all events between recommended_1min_demo_start_iso and recommended_1min_demo_end_iso with reminder_email_minutes=[1].",
                }

            # tool 2/13 execution: validate file format, size, encryption, and magic bytes (services/documents.py)
            if tool_name == "inspect_uploaded_file":
                res = inspect_uploaded_file(self.file_registry, str(args.get("file_id", "")))
                if not res.get("is_valid"):
                    self.metrics["file_rejected"] = True
                return res

            # tool 3/13 execution: convert word .docx/.doc to pdf before ingestion (services/documents.py)
            if tool_name == "convert_word_to_pdf":
                res = convert_word_to_pdf(self.file_registry, str(args.get("file_id", "")))
                if res.get("ok") and not res.get("already_pdf"):
                    self.metrics["word_converted_to_pdf"] = True
                    self.metrics["converted_pdf_file_id"] = res.get("converted_pdf_file_id")
                return res

            # tool 4/13 execution: extract raw text and tables from validated/converted pdf (services/documents.py)
            if tool_name == "extract_pdf_text":
                return extract_pdf_text(self.file_registry, str(args.get("file_id", "")))

            # tool 5/13 execution: ocr fallback using gemini vision for scanned image pdfs (services/documents.py)
            if tool_name == "extract_scanned_pdf_with_gemini":
                return extract_scanned_pdf_with_gemini(
                    self.file_registry,
                    str(args.get("file_id", "")),
                    api_key=self.api_key,
                    model_name=self.model_name,
                )

            # tool 6/13 execution: read active calendar backend status and timezone (services/calendar_service.py)
            if tool_name == "get_calendar_status":
                status = self.calendar_manager.get_status(self.calendar_mode)
                self.metrics["calendar_mode_used"] = status["mode"]
                return {"ok": True, **status}

            # tool 7/13 execution: fetch existing calendar events so we can check conflicts (services/calendar_service.py)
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

            # tool 8/13 execution: check overlaps, crunch days, and missing prep blocks (services/scheduler.py)
            if tool_name == "analyze_schedule_and_conflicts":
                proposed = self._coerce_event_list(args.get("proposed_events"))
                is_1min = bool(args.get("is_1min_demo", False))
                status = self.calendar_manager.get_status(self.calendar_mode)
                tz_name = status["timezone"]

                # pull existing events automatically if the model hasn't listed them yet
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

            # tool 9/13 execution: create events with email/popup reminders and duplicate protection (services/calendar_service.py)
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

            # tool 10/13 execution: edit or move an existing calendar event (services/calendar_service.py)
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

            # tool 11/13 execution: delete one calendar event by id (services/calendar_service.py)
            if tool_name == "delete_calendar_event":
                return self.calendar_manager.delete_event(
                    event_id=str(args.get("event_id", "")),
                    requested_mode=self.calendar_mode,
                )

            # tool 12/13 execution: clear agent-created events (optionally for one course) (services/calendar_service.py)
            if tool_name == "clear_agent_scheduled_events":
                return self.calendar_manager.clear_agent_events(
                    course_code=args.get("course_code"),
                    requested_mode=self.calendar_mode,
                )

            # tool 13/13 execution: write scheduled events into a downloadable .ics file (services/calendar_service.py)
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
            return {"ok": False, "error": f"Tool '{tool_name}' failed: {exc}"}


# helper utilities for trace formatting and extracting gemini function calls from response parts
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


# splits one gemini response message into thoughts, plain text, and requested function_call objects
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


# main multi-turn agent controller (runs the observe -> reason -> call tool -> observe loop)
class CoursePlannerAgent:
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
        # retry on temporary 429/503 spikes and fall back to another flash model if needed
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
        calendar_manager_override: CalendarManager | None = None,
    ) -> dict[str, Any]:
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
                "Missing Gemini API key. Paste your key in the top bar or set GEMINI_API_KEY in .env "
                "(https://aistudio.google.com/apikey)."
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

        # merge single file_id and file_ids list without duplicates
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
                file_lines.append(f"  {idx}. file_id={fid} | filename={fname}")
            header = (
                f"Uploaded course files ({len(all_file_ids)} files, plan them together):"
                if len(all_file_ids) > 1
                else "Uploaded course file:"
            )
            prompt_parts.append(
                f"{header}\n"
                + "\n".join(file_lines)
                + f"\ntest_1min_mode: {str(test_1min_mode).lower()}"
                + f"\ncalendar_mode: {calendar_mode}"
            )
        else:
            prompt_parts.append(
                f"Follow-up calendar request:\ntest_1min_mode: {str(test_1min_mode).lower()}\ncalendar_mode: {calendar_mode}"
            )

        if study_preferences.strip():
            prompt_parts.append(f"Study preferences:\n{study_preferences.strip()}")

        default_msg = (
            "Check the uploaded file(s), convert any Word docs to PDF first, read the syllabus details, "
            "check my calendar for conflicts, schedule all deadlines and study checkpoints with descriptions "
            "and email reminders, and export an .ics backup."
            if all_file_ids
            else "Help me with my course schedule."
        )
        prompt_parts.append(f"User message:\n{(user_message or '').strip() or default_msg}")
        composed_prompt = "\n\n".join(prompt_parts)

        from google import genai
        from google.genai import types

        history = self._sessions.setdefault(resolved_session_id, [])
        history.append(types.Content(role="user", parts=[types.Part.from_text(text=composed_prompt)]))

        # create the tool executor and configure gemini with the system prompt and all 13 tool declarations
        # automatic_function_calling is disabled so our loop below can execute, time, and stream each tool call live
        executor = ToolExecutor(
            file_registry=self.file_registry,
            calendar_manager=calendar_manager_override or self.calendar_manager,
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
            # multi-turn agent loop: ask gemini what to do next, run requested tools, feed results back
            for turn in range(1, self.cfg.max_agent_turns + 1):
                # step a: send current conversation history + tool results to gemini
                turn_start = time.perf_counter()
                response, used_model, was_fallback = self._call_gemini_with_retry(
                    client=client,
                    model=resolved_model,
                    contents=history,
                    gen_config=gen_config,
                )
                llm_ms = int((time.perf_counter() - turn_start) * 1000)

                # step b: record gemini api call timing and token usage for the live chart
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
                    err = "Gemini returned an empty response."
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

                # step c: save gemini's message to history and inspect whether it asked for tool calls
                model_content = candidates[0].content
                history.append(model_content)

                thoughts, texts, calls = _extract_part_text_and_calls(model_content)
                if thoughts:
                    emit("thought", turn, content="\n".join(thoughts).strip(), duration_ms=llm_ms)
                elif texts and calls:
                    emit("thought", turn, content="\n".join(texts).strip(), duration_ms=llm_ms)

                # step d: exit condition, if gemini returned no function_calls then its text is the final answer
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

                # step e: execute every tool call gemini requested via the tool executor and send results back in history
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

                # feed all tool results back to gemini so the next turn can observe them and decide what to do next
                history.append(types.Content(role="user", parts=response_parts))

            warn_msg = (
                f"Reached max limit of {self.cfg.max_agent_turns} turns. "
                "Check the trace and send a follow-up if anything still needs to be done."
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
                friendly = "Invalid Google AI Studio API key. Double-check your key and try again."
            elif "404" in raw_err and "model" in raw_err.lower():
                friendly = f"Model '{resolved_model}' wasn't available for this key. Try gemini-3.5-flash-lite."
            elif "429" in raw_err or "resource_exhausted" in raw_err.lower():
                friendly = "Free-tier rate limit hit. Wait ~30 seconds and try again."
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


# quick cli runner so agent_core.py can also be executed directly
def _cli_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the course planner agent directly from the terminal.")
    parser.add_argument("files", nargs="+", help="One or more .pdf / .docx / .doc course plan files.")
    parser.add_argument("--api-key", default=None, help="Gemini API key (or set GEMINI_API_KEY in .env).")
    parser.add_argument("--model", default=None, help="Gemini model name (default: gemini-3.5-flash-lite).")
    parser.add_argument("--mode", choices=["auto", "google", "sandbox"], default="auto", help="Calendar backend mode.")
    parser.add_argument("--one-min", action="store_true", help="Schedule over 1 minute for testing.")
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
            print(f"\n[turn {t} | thought] {ev.get('content')}")
        elif k == "tool_call":
            print(f"[turn {t} | call] -> {ev.get('tool_name')}({json.dumps(ev.get('tool_args', {}))[:220]})")
        elif k == "tool_result":
            c = ev.get("content")
            ok = c.get("ok") if isinstance(c, dict) else True
            print(f"[turn {t} | result] <- {ev.get('tool_name')} (ok={ok}, {ev.get('duration_ms')}ms)")
        elif k == "error":
            print(f"[error] {ev.get('content')}", file=sys.stderr)

    result = agent.run(
        user_message=args.prompt,
        file_ids=fids,
        api_key=args.api_key or default_config.gemini_api_key,
        model=args.model or default_config.gemini_model,
        calendar_mode=args.mode,
        test_1min_mode=args.one_min,
        on_event=_trace,
    )
    print()
    print(result.get("final_response", ""))
    print()
    print("analytics:", json.dumps(result.get("analytics", {}).get("run", {}), indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(_cli_main())
