"""AI Task Planning and Natural Language Proposal Engine (proposal-only, never mutates)."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import database


DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


def _ai_config_file(instance_path: str | Path) -> Path:
    return Path(instance_path) / "ai_config.json"


def load_ai_config(instance_path: str | Path) -> dict[str, str]:
    """Load Gemini API key and model from environment or instance config."""
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    env_model = os.environ.get("GEMINI_MODEL", "").strip()
    config: dict[str, str] = {"gemini_api_key": env_key, "model": env_model or DEFAULT_GEMINI_MODEL}

    cfg_path = _ai_config_file(instance_path)
    if cfg_path.exists():
        try:
            saved = json.loads(cfg_path.read_text(encoding="utf-8"))
            if not config["gemini_api_key"]:
                config["gemini_api_key"] = str(saved.get("gemini_api_key", "")).strip()
            if not env_model and saved.get("model"):
                config["model"] = str(saved["model"]).strip()
        except (OSError, json.JSONDecodeError):
            pass
    return config


def save_ai_config(instance_path: str | Path, gemini_api_key: str, model: str = DEFAULT_GEMINI_MODEL) -> None:
    """Persist AI assistant configuration in the Flask instance directory."""
    path = _ai_config_file(instance_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"gemini_api_key": gemini_api_key.strip(), "model": model.strip() or DEFAULT_GEMINI_MODEL},
            indent=2,
        ),
        encoding="utf-8",
    )


def get_ai_status(instance_path: str | Path) -> dict[str, Any]:
    """Return AI provider status for UI display."""
    cfg = load_ai_config(instance_path)
    has_gemini = bool(cfg.get("gemini_api_key"))
    return {
        "gemini_configured": has_gemini,
        "provider": "gemini" if has_gemini else "local",
        "model": cfg["model"] if has_gemini else "Smart Local Planner",
    }


def _find_free_slot(
    existing_tasks: list[dict[str, Any]],
    target_date: date,
    duration_minutes: int,
    preferred_hour: int = 9,
) -> tuple[str, str]:
    """Find a non-overlapping HH:MM slot on target_date (or next available day)."""
    for day_offset in range(0, 14):
        day = target_date + timedelta(days=day_offset)
        day_iso = day.isoformat()
        busy: list[tuple[int, int]] = []
        for task in existing_tasks:
            if task.get("completed") or task.get("status") == "completed":
                continue
            if (task.get("start_date") or task.get("task_date")) != day_iso:
                continue
            hh, mm = map(int, str(task["start_time"]).split(":"))
            start_min = hh * 60 + mm
            busy.append((start_min, start_min + int(task["duration"])))

        start_scan = (preferred_hour * 60) if day_offset == 0 else (9 * 60)
        for candidate_start in range(max(8 * 60, start_scan), 20 * 60 - duration_minutes + 1, 30):
            candidate_end = candidate_start + duration_minutes
            if all(candidate_end <= b_start or candidate_start >= b_end for b_start, b_end in busy):
                return day_iso, f"{candidate_start // 60:02d}:{candidate_start % 60:02d}"
    return target_date.isoformat(), f"{preferred_hour:02d}:00"


def _parse_date_from_text(text: str, today: date) -> date:
    lower = text.lower()
    iso_match = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text)
    if iso_match:
        try:
            return date.fromisoformat(iso_match.group(1))
        except ValueError:
            pass
    if "day after tomorrow" in lower:
        return today + timedelta(days=2)
    if "tomorrow" in lower:
        return today + timedelta(days=1)
    if "next week" in lower:
        return today + timedelta(days=7)
    if "today" in lower or "tonight" in lower:
        return today
    for name, target_wd in WEEKDAYS.items():
        if re.search(rf"\b{name}\b", lower):
            delta = (target_wd - today.weekday()) % 7
            if delta == 0:
                delta = 7
            return today + timedelta(days=delta)
    return today


def _parse_time_from_text(text: str) -> str | None:
    ampm = re.search(r"\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", text, re.IGNORECASE)
    if ampm:
        hour = int(ampm.group(1))
        minute = int(ampm.group(2) or 0)
        mer = ampm.group(3).lower()
        if hour == 12:
            hour = 0 if mer == "am" else 12
        elif mer == "pm":
            hour += 12
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return f"{hour:02d}:{minute:02d}"

    hm = re.search(r"\b(?:at\s+)?([01]?\d|2[0-3]):([0-5]\d)\b", text)
    if hm:
        return f"{int(hm.group(1)):02d}:{int(hm.group(2)):02d}"
    return None


def _parse_duration_from_text(text: str, default: int = 45) -> int:
    hrs = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b", text, re.IGNORECASE)
    if hrs:
        return max(5, min(1440, int(round(float(hrs.group(1)) * 60))))
    mins = re.search(r"\b(\d+)\s*(?:minutes?|mins?|m)\b", text, re.IGNORECASE)
    if mins:
        return max(5, min(1440, int(mins.group(1))))
    return default


def _parse_priority_from_text(text: str) -> str:
    lower = text.lower()
    if any(word in lower for word in ("high priority", "urgent", "critical", "asap", "high")):
        return "high"
    if any(word in lower for word in ("low priority", "whenever", "low")):
        return "low"
    return "medium"


def _parse_reminder_from_text(text: str) -> int:
    match = re.search(r"remind(?:er)?\s*(?:me\s*)?(\d+)\s*(?:min|minutes|m)\b", text, re.IGNORECASE)
    if match:
        return max(0, min(1440, int(match.group(1))))
    return 15


def _infer_category(text: str, default: str = "General") -> str:
    lower = text.lower()
    if any(w in lower for w in ("sprint", "client", "meeting", "deploy", "code", "project", "report", "work")):
        return "Work"
    if any(w in lower for w in ("study", "exam", "course", "read", "lecture", "research")):
        return "Study"
    if any(w in lower for w in ("gym", "workout", "doctor", "dentist", "health", "run")):
        return "Health"
    if any(w in lower for w in ("grocery", "home", "family", "trip", "personal")):
        return "Personal"
    return default


def _normalize_item(raw: dict[str, Any], default_date: date) -> dict[str, Any]:
    start_date = str(raw.get("start_date") or raw.get("date") or default_date.isoformat())
    try:
        date.fromisoformat(start_date)
    except ValueError:
        start_date = default_date.isoformat()

    due_date = str(raw.get("due_date") or start_date)
    try:
        date.fromisoformat(due_date)
    except ValueError:
        due_date = start_date
    if due_date < start_date:
        due_date = start_date

    start_time = str(raw.get("start_time") or "09:00")
    try:
        time.fromisoformat(start_time)
    except ValueError:
        start_time = "09:00"

    try:
        duration = max(5, min(1440, int(raw.get("duration") or 45)))
    except (TypeError, ValueError):
        duration = 45

    priority = str(raw.get("priority") or "medium").lower()
    if priority not in {"high", "medium", "low"}:
        priority = "medium"

    try:
        reminder_minutes = max(0, min(1440, int(raw.get("reminder_minutes", 15))))
    except (TypeError, ValueError):
        reminder_minutes = 15

    end_time = database.compute_end_time(start_time, duration)
    title = str(raw.get("title") or "Planned Task").strip()[:160]
    description = str(raw.get("description") or "").strip()[:2000]
    category = str(raw.get("category") or "General").strip()[:60] or "General"
    target = str(raw.get("target") or "task")
    if target not in {"task", "google_calendar"}:
        target = "task"

    item: dict[str, Any] = {
        "title": title,
        "date": start_date,
        "start_date": start_date,
        "due_date": due_date,
        "start_time": start_time,
        "end_time": end_time,
        "duration": duration,
        "priority": priority,
        "description": description,
        "category": category,
        "status": "pending",
        "reminder_minutes": reminder_minutes,
        "target": target,
    }
    if raw.get("task_id") is not None:
        item["task_id"] = int(raw["task_id"])
    return item


def _build_project_steps(
    goal: str,
    start_day: date,
    due_day: date,
    category: str,
    existing_tasks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Create a structured 5-step project breakdown spaced across the date window."""
    clean_goal = re.sub(
        r"^(?:break\s*down|create\s+a\s+project\s+plan\s+for|plan\s+project|plan)\s+",
        "",
        goal.strip(),
        flags=re.IGNORECASE,
    ).strip(" .:")
    clean_goal = clean_goal or "Project"
    short_goal = clean_goal[:60]

    step_templates = [
        (f"Define scope & requirements: {short_goal}", "high", 45, "Outline deliverables, constraints, and success criteria."),
        (f"Design architecture & milestones: {short_goal}", "high", 60, "Break deliverables into milestones and gather resources."),
        (f"Core execution phase 1: {short_goal}", "medium", 90, "Complete primary build or first draft of key deliverables."),
        (f"Core execution phase 2 & integration: {short_goal}", "medium", 90, "Finish remaining components and connect dependencies."),
        (f"Review, test & finalize: {short_goal}", "high", 45, "Verify quality, resolve open items, and prepare final handoff."),
    ]

    span_days = max(0, (due_day - start_day).days)
    simulated_schedule = list(existing_tasks)
    items: list[dict[str, Any]] = []

    for idx, (title, priority, duration, desc) in enumerate(step_templates):
        offset = int(round((idx / max(1, len(step_templates) - 1)) * span_days))
        step_date = start_day + timedelta(days=offset)
        slot_date, slot_time = _find_free_slot(simulated_schedule, step_date, duration, preferred_hour=9)
        item = _normalize_item(
            {
                "title": title,
                "start_date": slot_date,
                "due_date": max(slot_date, due_day.isoformat()) if idx == len(step_templates) - 1 else slot_date,
                "start_time": slot_time,
                "duration": duration,
                "priority": priority,
                "description": desc,
                "category": category,
                "reminder_minutes": 15,
                "target": "task",
            },
            start_day,
        )
        items.append(item)
        simulated_schedule.append({**item, "completed": False})
    return items


def _local_propose(
    prompt: str,
    existing_tasks: list[dict[str, Any]],
    mode: str = "auto",
    category: str = "",
    start_date_str: str = "",
    due_date_str: str = "",
) -> dict[str, Any]:
    today = date.today()
    lower = prompt.lower().strip()

    start_day = date.fromisoformat(start_date_str) if start_date_str else _parse_date_from_text(prompt, today)
    due_day = date.fromisoformat(due_date_str) if due_date_str else max(start_day + timedelta(days=4), _parse_date_from_text(prompt, today))
    chosen_category = category.strip() or _infer_category(prompt)

    # 1. Project Breakdown
    is_project = mode == "project_plan" or any(
        kw in lower for kw in ("break down", "project plan", "step-by-step", "steps for", "roadmap", "subtasks")
    )
    if is_project:
        items = _build_project_steps(prompt, start_day, due_day, chosen_category, existing_tasks)
        return {
            "provider": "local",
            "action_type": "create_tasks_batch",
            "summary": f"Proposed a {len(items)}-step project plan for \"{prompt.strip()}\".",
            "items": items,
        }

    # 2. Reschedule overdue tasks or a named task
    if mode == "reschedule" or any(kw in lower for kw in ("reschedule", "postpone", "move task", "shift")):
        pending = [t for t in existing_tasks if not t.get("completed")]
        overdue = [t for t in pending if (t.get("due_date") or t.get("start_date")) < today.isoformat()]
        matched = next((t for t in pending if t["title"].lower() in lower), None)
        targets = [matched] if matched else (overdue[:3] if overdue else pending[:1])
        if targets and targets[0] is not None:
            simulated = [t for t in existing_tasks if t["id"] not in {x["id"] for x in targets if x}]
            items = []
            target_day = _parse_date_from_text(prompt, today + timedelta(days=1)) if "tomorrow" in lower or any(w in lower for w in WEEKDAYS) else today
            parsed_time = _parse_time_from_text(prompt)
            for t in targets:
                if t is None:
                    continue
                if parsed_time and len(targets) == 1:
                    new_date, new_time = target_day.isoformat(), parsed_time
                else:
                    new_date, new_time = _find_free_slot(simulated, target_day, int(t["duration"]), preferred_hour=10)
                item = _normalize_item(
                    {
                        "task_id": t["id"],
                        "title": t["title"],
                        "start_date": new_date,
                        "due_date": max(new_date, t.get("due_date") or new_date),
                        "start_time": new_time,
                        "duration": t["duration"],
                        "priority": t["priority"],
                        "description": t.get("description") or t.get("notes") or "",
                        "category": t.get("category") or "General",
                        "reminder_minutes": t.get("reminder_minutes", 15),
                        "target": "task",
                    },
                    today,
                )
                items.append(item)
                simulated.append({**item, "completed": False})
            return {
                "provider": "local",
                "action_type": "reschedule_task",
                "summary": f"Proposed rescheduling {len(items)} task(s) to open time slots.",
                "items": items,
            }

    # 3. Complete or Delete an existing task by title
    if any(kw in lower for kw in ("mark complete", "complete ", "finish ", "done with ")):
        pending = [t for t in existing_tasks if not t.get("completed")]
        matched = next((t for t in pending if t["title"].lower() in lower), None)
        if matched:
            return {
                "provider": "local",
                "action_type": "complete_task",
                "summary": f"Proposed marking \"{matched['title']}\" as completed.",
                "items": [_normalize_item({"task_id": matched["id"], **matched}, today)],
            }

    if any(kw in lower for kw in ("delete ", "remove ")):
        matched = next((t for t in existing_tasks if t["title"].lower() in lower), None)
        if matched:
            return {
                "provider": "local",
                "action_type": "delete_task",
                "summary": f"Proposed deleting task \"{matched['title']}\".",
                "items": [_normalize_item({"task_id": matched["id"], **matched}, today)],
            }

    # 4. Single Task or Google Calendar Event from natural language
    is_calendar_event = mode == "calendar_event" or any(
        kw in lower for kw in ("calendar event", "google calendar", "meeting", "appointment", "sync event", "call with")
    )
    target_date = start_date_str and date.fromisoformat(start_date_str) or _parse_date_from_text(prompt, today)
    duration = _parse_duration_from_text(prompt, default=60 if is_calendar_event else 45)
    parsed_time = _parse_time_from_text(prompt)
    if parsed_time:
        slot_date, slot_time = target_date.isoformat(), parsed_time
    else:
        slot_date, slot_time = _find_free_slot(existing_tasks, target_date, duration, preferred_hour=10)

    priority = _parse_priority_from_text(prompt)
    reminder = _parse_reminder_from_text(prompt)

    # Extract concise title
    cleaned = re.sub(
        r"^(?:please\s+)?(?:add|create|schedule|plan|book|set up)\s+(?:a\s+|an\s+)?(?:new\s+)?(?:calendar\s+event|google\s+calendar\s+event|event|task|meeting)?\s*(?:for|called|titled|to)?\s*",
        "",
        prompt.strip(),
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\b(?:with\s+(?:high|medium|low)\s+priority|(?:high|medium|low)\s+priority|remind(?:er)?\s*(?:me\s*)?\d+\s*(?:min|minutes|m))\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip(" ,.-")
    title = (cleaned[:120] or prompt.strip()[:120] or "New Scheduled Item").capitalize()

    item = _normalize_item(
        {
            "title": title,
            "start_date": slot_date,
            "due_date": due_date_str or slot_date,
            "start_time": slot_time,
            "duration": duration,
            "priority": priority,
            "description": prompt.strip(),
            "category": chosen_category,
            "reminder_minutes": reminder,
            "target": "google_calendar" if is_calendar_event else "task",
        },
        today,
    )
    return {
        "provider": "local",
        "action_type": "create_calendar_event" if is_calendar_event else "create_task",
        "summary": (
            f"Proposed Google Calendar event \"{item['title']}\" on {item['start_date']}."
            if is_calendar_event
            else f"Proposed new task \"{item['title']}\" scheduled for {item['start_date']}."
        ),
        "items": [item],
    }


def _call_gemini_proposal(
    api_key: str,
    model: str,
    prompt: str,
    existing_tasks: list[dict[str, Any]],
    mode: str,
    category: str,
    start_date_str: str,
    due_date_str: str,
) -> dict[str, Any]:
    today_iso = date.today().isoformat()
    compact_tasks = [
        {
            "id": t["id"],
            "title": t["title"],
            "start_date": t["start_date"],
            "due_date": t["due_date"],
            "start_time": t["start_time"],
            "duration": t["duration"],
            "priority": t["priority"],
            "status": t["status"],
            "category": t["category"],
        }
        for t in existing_tasks[:25]
    ]
    system_prompt = (
        "You are an intelligent task organizer and smart calendar assistant. "
        "Your ONLY job is to return a JSON proposal for user confirmation (never assume changes are applied). "
        f"Today's date is {today_iso}. "
        "Return strict JSON with keys: "
        '{"action_type": "create_task|create_tasks_batch|reschedule_task|complete_task|delete_task|create_calendar_event", '
        '"summary": "short explanation", '
        '"items": [{"task_id": null or int, "title": str, "start_date": "YYYY-MM-DD", "due_date": "YYYY-MM-DD", '
        '"start_time": "HH:MM", "duration": int(5..1440), "priority": "high|medium|low", '
        '"description": str, "category": str, "reminder_minutes": int, "target": "task|google_calendar"}]}. '
        "Avoid scheduling overlaps with existing pending tasks whenever possible."
    )
    user_context = {
        "request": prompt,
        "mode": mode,
        "preferred_category": category or "General",
        "preferred_start_date": start_date_str or today_iso,
        "preferred_due_date": due_date_str or "",
        "existing_tasks": compact_tasks,
    }
    body = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": json.dumps(user_context)}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.3},
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    text = (
        data.get("candidates", [{}])[0]
        .get("content", {})
        .get("parts", [{}])[0]
        .get("text", "{}")
    )
    parsed = json.loads(text)
    raw_items = parsed.get("items") or []
    if not raw_items:
        raise ValueError("Gemini returned no proposed items.")

    normalized_items = [_normalize_item(item, date.today()) for item in raw_items]
    action_type = str(parsed.get("action_type") or "create_task")
    allowed_actions = {
        "create_task",
        "create_tasks_batch",
        "reschedule_task",
        "complete_task",
        "delete_task",
        "create_calendar_event",
    }
    if action_type not in allowed_actions:
        action_type = "create_tasks_batch" if len(normalized_items) > 1 else "create_task"

    return {
        "provider": "gemini",
        "action_type": action_type,
        "summary": str(parsed.get("summary") or "AI-generated schedule proposal."),
        "items": normalized_items,
    }


def generate_proposal(
    instance_path: str | Path,
    prompt: str,
    existing_tasks: list[dict[str, Any]],
    mode: str = "auto",
    category: str = "",
    start_date_str: str = "",
    due_date_str: str = "",
) -> dict[str, Any]:
    """Generate a confirmation-ready proposal using Gemini (if configured) or Local Smart Planner."""
    cfg = load_ai_config(instance_path)
    proposal: dict[str, Any] | None = None
    warning = ""

    if cfg.get("gemini_api_key"):
        try:
            proposal = _call_gemini_proposal(
                cfg["gemini_api_key"],
                cfg["model"],
                prompt,
                existing_tasks,
                mode,
                category,
                start_date_str,
                due_date_str,
            )
        except (urllib.error.URLError, urllib.error.HTTPError, ValueError, KeyError, json.JSONDecodeError) as exc:
            warning = f"Gemini unavailable ({exc}); used Smart Local Planner instead."

    if proposal is None:
        proposal = _local_propose(
            prompt,
            existing_tasks,
            mode=mode,
            category=category,
            start_date_str=start_date_str,
            due_date_str=due_date_str,
        )

    # Check candidate schedule clashes against existing pending tasks.
    proposed_clashes: list[dict[str, str]] = []
    if proposal["action_type"] in {"create_task", "create_tasks_batch", "create_calendar_event", "reschedule_task"}:
        rescheduled_ids = {item.get("task_id") for item in proposal["items"] if item.get("task_id")}
        base_tasks = [t for t in existing_tasks if t["id"] not in rescheduled_ids]
        combined = base_tasks + [{**item, "completed": False, "status": "pending"} for item in proposal["items"]]
        proposed_titles = {item["title"] for item in proposal["items"]}
        for clash in database.find_clashes(combined):
            if clash["first"] in proposed_titles or clash["second"] in proposed_titles:
                proposed_clashes.append(clash)

    proposal["clashes"] = proposed_clashes
    proposal["confirmation_prompt"] = "Would you like me to proceed with these changes?"
    if warning:
        proposal["warning"] = warning
    return proposal
