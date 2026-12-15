"""iCalendar generation helpers."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable


def escape_text(value: str) -> str:
    """Escape iCalendar text values."""
    return (
        value.replace("\\", "\\\\")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def fold_line(line: str, limit: int = 75) -> str:
    """Fold a content line without splitting UTF-8 characters."""
    chunks: list[str] = []
    current = ""
    current_bytes = 0
    for character in line:
        char_bytes = len(character.encode("utf-8"))
        if current_bytes + char_bytes > limit:
            chunks.append(current)
            current = " " + character
            current_bytes = 1 + char_bytes
        else:
            current += character
            current_bytes += char_bytes
    chunks.append(current)
    return "\r\n".join(chunks)


def sanitize_filename(title: str) -> str:
    """Create a safe, readable filename stem."""
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", ascii_title).strip(".-_")
    return (cleaned[:80] or "task-event")


def _event_lines(task: dict[str, Any]) -> list[str]:
    task_day = str(task.get("start_date") or task["task_date"])
    start = datetime.strptime(
        f"{task_day} {task['start_time']}", "%Y-%m-%d %H:%M"
    )
    end = start + timedelta(minutes=int(task["duration"]))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    task_id = task.get("id", "task")
    lines = [
        "BEGIN:VEVENT",
        f"UID:task-{task_id}@smart-planner.local",
        f"DTSTAMP:{stamp}",
        f"DTSTART:{start.strftime('%Y%m%dT%H%M%S')}",
        f"DTEND:{end.strftime('%Y%m%dT%H%M%S')}",
        f"SUMMARY:{escape_text(str(task['title']))}",
    ]
    notes = str(task.get("description") or task.get("notes") or "")
    if notes:
        lines.append(f"DESCRIPTION:{escape_text(notes)}")
    reminder_minutes = max(0, int(task.get("reminder_minutes", 15)))
    lines.extend(
        [
            "BEGIN:VALARM",
            f"TRIGGER:-PT{reminder_minutes}M",
            "ACTION:DISPLAY",
            f"DESCRIPTION:{escape_text(str(task['title']))}",
            "END:VALARM",
            "END:VEVENT",
        ]
    )
    return lines


def generate_ics(tasks: Iterable[dict[str, Any]]) -> str:
    """Generate a standards-compatible iCalendar document."""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Smart Task Planner//EN"]
    for task in tasks:
        lines.extend(_event_lines(task))
    lines.append("END:VCALENDAR")
    return "\r\n".join(fold_line(line) for line in lines) + "\r\n"
