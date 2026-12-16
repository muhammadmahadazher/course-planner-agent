"""Deterministic schedule validation, conflict detection, and workload analysis."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo


FIXED_EVENT_TYPES = {"exam", "deadline", "quiz", "assignment", "project", "lecture"}


def get_zone(tz_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return ZoneInfo("UTC")


def parse_iso_datetime(value: str, tz_name: str = "UTC") -> datetime:
    """Parse ISO-8601 datetime string into a timezone-aware datetime."""
    if not value or not isinstance(value, str):
        raise ValueError("Timestamp must be a non-empty ISO-8601 string.")
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    tz = get_zone(tz_name)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def compute_event_fingerprint(course_code: str, title: str, start_iso: str) -> str:
    """Generate a deterministic fingerprint to prevent duplicate scheduling on re-uploads."""
    norm_course = re.sub(r"\s+", " ", (course_code or "GENERAL").strip().upper())
    norm_title = re.sub(r"[^a-z0-9]+", " ", (title or "").strip().lower()).strip()
    # Normalize start to minute-and-second precision in UTC if parseable
    try:
        dt = datetime.fromisoformat(start_iso.strip().replace("Z", "+00:00"))
        norm_start = dt.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%S")
    except Exception:
        norm_start = start_iso.strip()
    raw = f"{norm_course}|{norm_title}|{norm_start}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _intervals_overlap(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    return a_start < b_end and b_start < a_end


def _find_nearby_free_slot(
    target_start: datetime,
    duration: timedelta,
    busy_intervals: list[tuple[datetime, datetime]],
    step_minutes: int = 30,
    max_attempts: int = 16,
) -> str | None:
    """Suggest the nearest conflict-free slot after or before the conflicting time."""
    step = timedelta(minutes=step_minutes) if duration >= timedelta(minutes=5) else max(duration, timedelta(seconds=15))
    for offset in range(1, max_attempts + 1):
        for direction in (1, -1):
            cand_start = target_start + direction * offset * step
            cand_end = cand_start + duration
            if not any(_intervals_overlap(cand_start, cand_end, b0, b1) for b0, b1 in busy_intervals):
                return f"{cand_start.isoformat()} to {cand_end.isoformat()}"
    return None


def analyze_schedule_and_conflicts(
    proposed_events: list[dict[str, Any]],
    existing_events: list[dict[str, Any]],
    timezone_name: str = "UTC",
    now_iso: str | None = None,
    is_1min_demo: bool = False,
) -> dict[str, Any]:
    """Validate proposed course events against existing calendar events, time bounds, and workload."""
    tz = get_zone(timezone_name)
    now_dt = parse_iso_datetime(now_iso, timezone_name) if now_iso else datetime.now(tz)

    if not proposed_events:
        return {
            "ok": False,
            "has_issues": True,
            "error": "No proposed events were provided for analysis.",
        }

    # Parse existing calendar events
    parsed_existing: list[dict[str, Any]] = []
    existing_fingerprints: set[str] = set()
    busy_intervals: list[tuple[datetime, datetime]] = []

    for ev in existing_events or []:
        try:
            s_raw = ev.get("start_iso") or (ev.get("start") or {}).get("dateTime")
            e_raw = ev.get("end_iso") or (ev.get("end") or {}).get("dateTime")
            if not s_raw or not e_raw:
                continue
            s_dt = parse_iso_datetime(s_raw, timezone_name)
            e_dt = parse_iso_datetime(e_raw, timezone_name)
            fp = ev.get("fingerprint") or ((ev.get("extendedProperties") or {}).get("private") or {}).get("fingerprint")
            if fp:
                existing_fingerprints.add(fp)
            parsed_existing.append(
                {
                    "id": ev.get("id", ""),
                    "title": ev.get("title") or ev.get("summary") or "(Untitled Event)",
                    "start": s_dt,
                    "end": e_dt,
                    "source": ev.get("source")
                    or ((ev.get("extendedProperties") or {}).get("private") or {}).get("source", "user"),
                    "fingerprint": fp,
                }
            )
            busy_intervals.append((s_dt, e_dt))
        except Exception:
            continue

    validation_errors: list[dict[str, Any]] = []
    conflicts_with_existing: list[dict[str, Any]] = []
    internal_overlaps: list[dict[str, Any]] = []
    past_events: list[dict[str, Any]] = []
    duplicate_events: list[dict[str, Any]] = []
    reminder_warnings: list[dict[str, Any]] = []
    daily_study_minutes: dict[str, float] = {}
    per_course_counts: dict[str, int] = {}
    per_course_study_counts: dict[str, int] = {}
    daily_graded_by_course: dict[str, list[dict[str, str]]] = {}

    parsed_proposed: list[dict[str, Any]] = []

    for idx, ev in enumerate(proposed_events):
        title = str(ev.get("title", "")).strip()
        start_raw = str(ev.get("start_iso", "")).strip()
        end_raw = str(ev.get("end_iso", "")).strip()
        desc = str(ev.get("description", "")).strip()
        ev_type = str(ev.get("event_type", "study_session")).strip().lower()
        course_code = str(ev.get("course_code", "GENERAL")).strip()
        email_mins = ev.get("reminder_email_minutes")

        if not title:
            validation_errors.append({"index": idx, "error": "Event is missing a title."})
            continue
        if not desc or len(desc) < 15:
            reminder_warnings.append(
                {
                    "index": idx,
                    "title": title,
                    "warning": "Description is too short. Include what deadline is due or what topics should be studied by this checkpoint.",
                }
            )

        if not email_mins:
            reminder_warnings.append(
                {
                    "index": idx,
                    "title": title,
                    "warning": "No email reminder configured. Add at least one reminder_email_minutes entry so Google Calendar emails the user.",
                }
            )

        try:
            s_dt = parse_iso_datetime(start_raw, timezone_name)
            e_dt = parse_iso_datetime(end_raw, timezone_name)
        except Exception as exc:
            validation_errors.append({"index": idx, "title": title, "error": f"Invalid timestamp: {exc}"})
            continue

        if e_dt <= s_dt:
            validation_errors.append(
                {
                    "index": idx,
                    "title": title,
                    "error": f"end_iso ({end_raw}) must be strictly after start_iso ({start_raw}).",
                }
            )
            continue

        fp = compute_event_fingerprint(course_code, title, s_dt.isoformat())
        if fp in existing_fingerprints:
            duplicate_events.append(
                {
                    "index": idx,
                    "title": title,
                    "start_iso": s_dt.isoformat(),
                    "fingerprint": fp,
                    "reason": "An identical course event already exists on the calendar.",
                }
            )

        # Past event warning (allow 10s clock skew)
        if s_dt < (now_dt - timedelta(seconds=10)):
            past_events.append(
                {
                    "index": idx,
                    "title": title,
                    "start_iso": s_dt.isoformat(),
                    "now_iso": now_dt.isoformat(),
                    "reason": "Scheduled start time is in the past.",
                }
            )

        # Check reminders wouldn't fire strictly in the past for near-term demo events
        if email_mins and isinstance(email_mins, list):
            for mins in email_mins:
                try:
                    m_int = int(mins)
                    if m_int < 0 or m_int > 40320:
                        validation_errors.append(
                            {"index": idx, "title": title, "error": f"Invalid email reminder minutes: {m_int} (must be 0..40320)."}
                        )
                    elif (s_dt - timedelta(minutes=m_int)) < (now_dt - timedelta(seconds=30)) and s_dt > now_dt:
                        reminder_warnings.append(
                            {
                                "index": idx,
                                "title": title,
                                "warning": (
                                    f"Email reminder ({m_int} min before start) falls in the past relative to now ({now_dt.isoformat()}). "
                                    "Adjust start time slightly further ahead or lower reminder minutes so the email actually triggers."
                                ),
                            }
                        )
                except Exception:
                    validation_errors.append({"index": idx, "title": title, "error": f"Non-integer reminder minutes: {mins}"})

        # Track study workload & multi-course balance
        norm_course = (course_code or "GENERAL").strip().upper()
        per_course_counts[norm_course] = per_course_counts.get(norm_course, 0) + 1
        if ev_type in {"study_session", "milestone_check"}:
            per_course_study_counts[norm_course] = per_course_study_counts.get(norm_course, 0) + 1
            if not is_1min_demo:
                day_key = s_dt.strftime("%Y-%m-%d")
                daily_study_minutes[day_key] = daily_study_minutes.get(day_key, 0.0) + (e_dt - s_dt).total_seconds() / 60.0
        elif ev_type in {"exam", "deadline", "assignment", "quiz", "project"} and not is_1min_demo:
            day_key = s_dt.strftime("%Y-%m-%d")
            daily_graded_by_course.setdefault(day_key, []).append(
                {"course_code": norm_course, "title": title, "event_type": ev_type}
            )

        parsed_proposed.append(
            {
                "index": idx,
                "title": title,
                "course_code": norm_course,
                "event_type": ev_type,
                "start": s_dt,
                "end": e_dt,
                "fingerprint": fp,
            }
        )

    all_busy = list(busy_intervals) + [(p["start"], p["end"]) for p in parsed_proposed]

    # Check conflicts with existing calendar events
    for p in parsed_proposed:
        for ex in parsed_existing:
            if ex["fingerprint"] and ex["fingerprint"] == p["fingerprint"]:
                continue  # Already flagged as duplicate
            if _intervals_overlap(p["start"], p["end"], ex["start"], ex["end"]):
                duration = p["end"] - p["start"]
                suggestion = _find_nearby_free_slot(p["start"], duration, all_busy)
                is_movable = p["event_type"] not in FIXED_EVENT_TYPES
                conflicts_with_existing.append(
                    {
                        "proposed_index": p["index"],
                        "proposed_title": p["title"],
                        "proposed_type": p["event_type"],
                        "proposed_window": f"{p['start'].isoformat()} to {p['end'].isoformat()}",
                        "conflicts_with": ex["title"],
                        "existing_window": f"{ex['start'].isoformat()} to {ex['end'].isoformat()}",
                        "recommended_action": (
                            f"Move this {p['event_type']} to a conflict-free slot such as {suggestion}"
                            if is_movable and suggestion
                            else (
                                "Keep fixed academic deadline/exam time, but note the conflict clearly in the event description."
                                if not is_movable
                                else "Reschedule to a non-overlapping time window."
                            )
                        ),
                    }
                )

    # Check internal overlaps between proposed events
    for i in range(len(parsed_proposed)):
        for j in range(i + 1, len(parsed_proposed)):
            a, b = parsed_proposed[i], parsed_proposed[j]
            if _intervals_overlap(a["start"], a["end"], b["start"], b["end"]):
                internal_overlaps.append(
                    {
                        "event_a": a["title"],
                        "event_b": b["title"],
                        "window_a": f"{a['start'].isoformat()} to {a['end'].isoformat()}",
                        "window_b": f"{b['start'].isoformat()} to {b['end'].isoformat()}",
                    }
                )

    overload_days = [
        {"date": day, "total_study_hours": round(mins / 60.0, 2)}
        for day, mins in sorted(daily_study_minutes.items())
        if mins > 360  # > 6 hours/day
    ]

    # Multi-course crunch detection (same day has graded exams/deadlines from 2+ distinct courses)
    multi_course_crunch_days: list[dict[str, Any]] = []
    for day, graded_items in sorted(daily_graded_by_course.items()):
        distinct_courses = sorted({item["course_code"] for item in graded_items})
        if len(distinct_courses) >= 2:
            multi_course_crunch_days.append(
                {
                    "date": day,
                    "courses_involved": distinct_courses,
                    "assessments": graded_items,
                    "recommendation": (
                        "Multiple courses have graded assessments on this day — front-load proactive "
                        "study sessions 3-7 days earlier and mention the multi-course crunch in reminder descriptions."
                    ),
                }
            )

    # Check whether every course got at least one proactive study/prep checkpoint
    courses_missing_study_prep = [
        c for c in sorted(per_course_counts) if per_course_study_counts.get(c, 0) == 0
    ]
    if courses_missing_study_prep:
        reminder_warnings.append(
            {
                "warning": (
                    f"Course(s) {courses_missing_study_prep} have raw deadlines scheduled but NO proactive "
                    "study_session / milestone_check events! Add at least one proactive study checkpoint per course "
                    "telling the student what chapters they should have studied before upcoming exams."
                )
            }
        )

    # Check 1-minute span compliance if requested
    span_info: dict[str, Any] = {}
    if parsed_proposed:
        earliest = min(p["start"] for p in parsed_proposed)
        latest = max(p["end"] for p in parsed_proposed)
        span_seconds = (latest - earliest).total_seconds()
        span_info = {
            "earliest_start": earliest.isoformat(),
            "latest_end": latest.isoformat(),
            "total_span_seconds": round(span_seconds, 1),
        }
        if is_1min_demo and span_seconds > 95:
            reminder_warnings.append(
                {
                    "warning": (
                        f"1-minute demo mode is enabled, but schedule spans {span_seconds:.0f}s "
                        "(expected ~60s total from first start to last end)."
                    )
                }
            )

    has_blocking_issues = bool(validation_errors or conflicts_with_existing or internal_overlaps)
    has_any_issues = bool(
        has_blocking_issues or past_events or duplicate_events or reminder_warnings or overload_days
    )

    return {
        "ok": not has_blocking_issues,
        "has_blocking_issues": has_blocking_issues,
        "has_any_issues": has_any_issues,
        "total_proposed": len(proposed_events),
        "valid_count": len(parsed_proposed),
        "courses_detected": sorted(per_course_counts.keys()),
        "per_course_event_counts": per_course_counts,
        "per_course_study_prep_counts": per_course_study_counts,
        "multi_course_crunch_days": multi_course_crunch_days,
        "schedule_span": span_info,
        "validation_errors": validation_errors,
        "conflicts_with_existing_calendar": conflicts_with_existing,
        "internal_overlaps": internal_overlaps,
        "past_events": past_events,
        "duplicate_events": duplicate_events,
        "workload_overload_days": overload_days,
        "reminder_and_quality_warnings": reminder_warnings,
        "summary": (
            "Schedule passed all conflict and validation checks! Ready to call create_calendar_events_batch."
            if not has_any_issues
            else (
                "Blocking conflicts or validation errors detected — resolve them before creating events."
                if has_blocking_issues
                else "No blocking conflicts, but review warnings/duplicates/past-date notices before scheduling."
            )
        ),
    }
