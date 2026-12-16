"""End-to-end tests for single-file agent_core.py, live analytics, Sign Out, and FastAPI GUI endpoints."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from google.genai import types

from agent_core import CoursePlannerAgent
from gui.server import create_app
from services.calendar_service import CalendarManager
from services.config import AppConfig
from services.demos_generator import generate_1min_demo_docx
from services.documents import FileRegistry


class _FakeGeminiModels:
    """Deterministic multi-turn mock Gemini client proving autonomous multi-tool orchestration."""

    def __init__(self, script_fn):
        self._script_fn = script_fn
        self._turn = 0

    def generate_content(self, *, model, contents, config):
        self._turn += 1
        content = self._script_fn(self._turn, contents)
        usage = SimpleNamespace(prompt_token_count=120, candidates_token_count=45, total_token_count=165)
        return SimpleNamespace(candidates=[SimpleNamespace(content=content)], text="", usage_metadata=usage)


class _FakeGeminiClient:
    def __init__(self, script_fn):
        self.models = _FakeGeminiModels(script_fn)


def test_single_file_agent_loop_and_live_analytics(tmp_path: Path):
    cfg = AppConfig(project_root=tmp_path)
    cfg.ensure_directories()
    registry = FileRegistry(cfg)
    calendar = CalendarManager(cfg)
    calendar.reset_sandbox(seed_demo_busy_slots=False)

    docx_path = generate_1min_demo_docx(tmp_path / "word_1min.docx")
    rec = registry.register_existing_file(docx_path)
    state: dict[str, str] = {}

    def scripted_agent(turn: int, contents: list[types.Content]) -> types.Content:
        if contents and contents[-1].role == "user":
            for p in contents[-1].parts:
                fr = getattr(p, "function_response", None)
                if fr and fr.name == "convert_word_to_pdf":
                    state["converted_pdf_id"] = fr.response["converted_pdf_file_id"]
                if fr and fr.name == "get_current_datetime":
                    state["anchor"] = fr.response["recommended_1min_demo_start_iso"]

        if turn == 1:
            return types.Content(
                role="model",
                parts=[
                    types.Part.from_text(text="First, I will validate the uploaded file's format and magic bytes."),
                    types.Part.from_function_call(name="inspect_uploaded_file", args={"file_id": rec.file_id}),
                ],
            )
        if turn == 2:
            return types.Content(
                role="model",
                parts=[
                    types.Part.from_text(text="It is a valid .docx file. Converting Word to PDF before ingestion."),
                    types.Part.from_function_call(name="convert_word_to_pdf", args={"file_id": rec.file_id}),
                ],
            )
        if turn == 3:
            return types.Content(
                role="model",
                parts=[
                    types.Part.from_function_call(name="extract_pdf_text", args={"file_id": state["converted_pdf_id"]}),
                    types.Part.from_function_call(name="get_current_datetime", args={}),
                    types.Part.from_function_call(name="get_calendar_status", args={}),
                ],
            )
        if turn == 4:
            anchor_dt = datetime.fromisoformat(state["anchor"])
            state["ev1_start"] = anchor_dt.isoformat()
            state["ev1_end"] = (anchor_dt + timedelta(seconds=30)).isoformat()
            state["ev2_start"] = (anchor_dt + timedelta(seconds=30)).isoformat()
            state["ev2_end"] = (anchor_dt + timedelta(seconds=60)).isoformat()
            return types.Content(
                role="model",
                parts=[
                    types.Part.from_function_call(
                        name="list_calendar_events",
                        args={
                            "start_iso": (anchor_dt - timedelta(minutes=5)).isoformat(),
                            "end_iso": (anchor_dt + timedelta(minutes=10)).isoformat(),
                        },
                    )
                ],
            )
        if turn == 5:
            proposed = [
                {
                    "title": "[SE-305] Sprint 1 Study Checkpoint",
                    "start_iso": state["ev1_start"],
                    "end_iso": state["ev1_end"],
                    "description": "Have Chapters 1-2 (Requirements Engineering & Architecture) studied before Assignment 1.",
                    "event_type": "milestone_check",
                    "course_code": "SE-305",
                    "reminder_email_minutes": [1],
                    "reminder_popup_minutes": [1],
                },
                {
                    "title": "[SE-305] Final Exam",
                    "start_iso": state["ev2_start"],
                    "end_iso": state["ev2_end"],
                    "description": "Comprehensive Final Exam covering Architecture, DevOps, Security, and Cloud Deployment.",
                    "event_type": "exam",
                    "course_code": "SE-305",
                    "reminder_email_minutes": [1],
                    "reminder_popup_minutes": [0],
                },
            ]
            return types.Content(
                role="model",
                parts=[
                    types.Part.from_function_call(
                        name="analyze_schedule_and_conflicts",
                        args={"proposed_events": proposed, "is_1min_demo": True},
                    )
                ],
            )
        if turn == 6:
            events = [
                {
                    "title": "[SE-305] Sprint 1 Study Checkpoint",
                    "start_iso": state["ev1_start"],
                    "end_iso": state["ev1_end"],
                    "description": "Have Chapters 1-2 (Requirements Engineering & Architecture) studied before Assignment 1.",
                    "event_type": "milestone_check",
                    "course_code": "SE-305",
                    "reminder_email_minutes": [1],
                    "reminder_popup_minutes": [1],
                },
                {
                    "title": "[SE-305] Final Exam",
                    "start_iso": state["ev2_start"],
                    "end_iso": state["ev2_end"],
                    "description": "Comprehensive Final Exam covering Architecture, DevOps, Security, and Cloud Deployment.",
                    "event_type": "exam",
                    "course_code": "SE-305",
                    "reminder_email_minutes": [1],
                    "reminder_popup_minutes": [0],
                },
            ]
            return types.Content(
                role="model",
                parts=[
                    types.Part.from_function_call(name="create_calendar_events_batch", args={"events": events}),
                    types.Part.from_function_call(name="export_schedule_ics", args={"course_name": "SE305_1Min"}),
                ],
            )
        return types.Content(
            role="model",
            parts=[
                types.Part.from_text(
                    text="## Plan Complete\nConverted Word syllabus to PDF, verified 0 conflicts, scheduled 2 events with email reminders, and exported .ics."
                )
            ],
        )

    agent = CoursePlannerAgent(file_registry=registry, calendar_manager=calendar, app_config=cfg)
    result = agent.run(
        file_ids=[rec.file_id],
        calendar_mode="sandbox",
        test_1min_mode=True,
        client_override=_FakeGeminiClient(scripted_agent),
    )

    assert result["ok"] is True
    tel = result["telemetry"]
    assert tel["reasoning_turns"] == 7
    assert tel["total_tool_calls"] == 9
    assert tel["word_converted_to_pdf"] is True
    assert tel["events_created"] == 2
    assert tel["email_reminders_configured"] >= 2
    assert tel["ics_download_url"] is not None

    # Verify live analytics distribution captured Gemini LLM + Document + Calendar + Planning calls
    run_a = result["analytics"]["run"]
    assert run_a["gemini_llm_calls"] == 7
    assert run_a["gemini_tokens"]["total"] == 7 * 165
    dist = run_a["category_distribution"]
    assert dist["gemini_llm"] == 7
    assert dist["document"] == 3
    assert dist["calendar"] == 3
    assert dist["planning"] == 3
    assert run_a["total_calls"] == 16


def test_fastapi_gui_signout_and_analytics_endpoints(tmp_path: Path):
    cfg = AppConfig(project_root=tmp_path)
    app = create_app(cfg)
    client = TestClient(app)

    root_resp = client.get("/")
    assert root_resp.status_code == 200
    assert "Sign Out" in root_resp.text
    assert "Live Call Graph" in root_resp.text
    assert "agent_core.py" in root_resp.text

    health = client.get("/api/health").json()
    assert health["ok"] is True
    assert "analytics" in health

    # Test Sign Out removes token.json cleanly
    cfg.token_file.write_text('{"token": "dummy"}', encoding="utf-8")
    assert cfg.token_file.exists()
    signout_resp = client.post("/auth/google/signout").json()
    assert signout_resp["ok"] is True
    assert not cfg.token_file.exists()

    # Test analytics endpoint & reset
    an = client.get("/api/analytics").json()
    assert an["ok"] is True
    assert an["session"]["total_calls"] == 0
    rst = client.post("/api/analytics/reset").json()
    assert rst["ok"] is True

    # Load 1-min demo PDF & spoofed edge case
    demo_resp = client.post("/api/demos/load/demo_course_plan_1min.pdf").json()
    assert demo_resp["ok"] is True
    assert demo_resp["preflight_check"]["is_valid"] is True

    spoof_resp = client.post("/api/demos/load/fake_spoofed_extension.pdf").json()
    assert spoof_resp["preflight_check"]["error_code"] == "INVALID_PDF_MAGIC"
