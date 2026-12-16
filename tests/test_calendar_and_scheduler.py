"""Tests for conflict detection, duplicate prevention, email reminders, sandbox calendar, and .ics export."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from services.calendar_service import CalendarManager
from services.config import AppConfig
from services.scheduler import analyze_schedule_and_conflicts


def _make_cfg(tmp_path: Path) -> AppConfig:
    cfg = AppConfig(project_root=tmp_path)
    cfg.ensure_directories()
    return cfg


def test_conflict_detection_and_free_slot_suggestion():
    tz = ZoneInfo("UTC")
    now = datetime(2026, 12, 16, 10, 0, 0, tzinfo=tz)

    existing = [
        {
            "id": "busy1",
            "title": "Existing Work Shift",
            "start_iso": (now + timedelta(hours=8)).isoformat(),
            "end_iso": (now + timedelta(hours=10)).isoformat(),
        }
    ]
    proposed = [
        {
            "title": "[CS310] Study Session: Ch. 1-2",
            "start_iso": (now + timedelta(hours=8, minutes=30)).isoformat(),
            "end_iso": (now + timedelta(hours=9, minutes=30)).isoformat(),
            "description": "Study Chapters 1 and 2 before Quiz 1 and finish practice exercises.",
            "event_type": "study_session",
            "course_code": "CS310",
            "reminder_email_minutes": [60],
        }
    ]

    report = analyze_schedule_and_conflicts(
        proposed_events=proposed,
        existing_events=existing,
        timezone_name="UTC",
        now_iso=now.isoformat(),
    )
    assert report["ok"] is False
    assert report["has_blocking_issues"] is True
    assert len(report["conflicts_with_existing_calendar"]) == 1
    assert "Move this study_session" in report["conflicts_with_existing_calendar"][0]["recommended_action"]


def test_sandbox_batch_create_deduplication_and_ics_export(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    cal = CalendarManager(cfg)
    cal.reset_sandbox(seed_demo_busy_slots=False)

    tz = ZoneInfo("UTC")
    base = (datetime.now(tz) + timedelta(minutes=3)).replace(second=0, microsecond=0)
    events = [
        {
            "title": "[CS401] Study Milestone 1",
            "start_iso": base.isoformat(),
            "end_iso": (base + timedelta(seconds=15)).isoformat(),
            "description": "What you should have studied by now: Ch. 1-2 Agentic Loops & Tool Calling.",
            "event_type": "milestone_check",
            "course_code": "CS401",
            "reminder_email_minutes": [1],
            "reminder_popup_minutes": [1, 0],
        },
        {
            "title": "[CS401] Final Exam",
            "start_iso": (base + timedelta(seconds=45)).isoformat(),
            "end_iso": (base + timedelta(seconds=60)).isoformat(),
            "description": "Comprehensive Final Exam covering all modules.",
            "event_type": "exam",
            "course_code": "CS401",
            "reminder_email_minutes": [2, 1],
            "reminder_popup_minutes": [1],
        },
    ]

    first = cal.create_events_batch(events, requested_mode="sandbox")
    assert first["ok"] is True
    assert first["created_count"] == 2
    assert first["skipped_duplicate_count"] == 0
    for ev in first["created_events"]:
        assert any(r["method"] == "email" for r in ev["reminders"])

    second = cal.create_events_batch(events, requested_mode="sandbox")
    assert second["ok"] is True
    assert second["created_count"] == 0
    assert second["skipped_duplicate_count"] == 2

    ics = cal.export_agent_events_ics("CS401_1Min", requested_mode="sandbox")
    assert ics["ok"] is True
    assert ics["event_count"] == 2
    ics_text = Path(ics["path"]).read_text(encoding="utf-8")
    assert "BEGIN:VCALENDAR" in ics_text
    assert "ACTION:EMAIL" in ics_text
    assert "[CS401] Final Exam" in ics_text

    cleared = cal.clear_agent_events(course_code="CS401", requested_mode="sandbox")
    assert cleared["ok"] is True
    assert cleared["deleted_count"] == 2


def test_multi_course_crunch_and_missing_study_prep_warning():
    tz = ZoneInfo("UTC")
    now = datetime(2026, 12, 16, 8, 0, 0, tzinfo=tz)
    exam_day = now + timedelta(days=10)
    proposed = [
        {
            "title": "[CS-310] Final Exam",
            "start_iso": exam_day.replace(hour=9, minute=0).isoformat(),
            "end_iso": exam_day.replace(hour=12, minute=0).isoformat(),
            "description": "Cumulative CS-310 Machine Learning Final Exam covering Chapters 1-11.",
            "event_type": "exam",
            "course_code": "CS-310",
            "reminder_email_minutes": [1440, 60],
        },
        {
            "title": "[DS-220] Final Exam",
            "start_iso": exam_day.replace(hour=14, minute=0).isoformat(),
            "end_iso": exam_day.replace(hour=17, minute=0).isoformat(),
            "description": "Cumulative DS-220 Database Systems Final Exam covering Chapters 1-11.",
            "event_type": "exam",
            "course_code": "DS-220",
            "reminder_email_minutes": [1440, 60],
        },
    ]
    report = analyze_schedule_and_conflicts(
        proposed_events=proposed,
        existing_events=[],
        timezone_name="UTC",
        now_iso=now.isoformat(),
    )
    assert sorted(report["courses_detected"]) == ["CS-310", "DS-220"]
    assert len(report["multi_course_crunch_days"]) == 1
    assert any("NO proactive study_session" in w.get("warning", "") for w in report["reminder_and_quality_warnings"])
