"""Flask routes for Smart Task Planner & Smart Calendar Manager."""

from __future__ import annotations

import os
import secrets
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, make_response, redirect, render_template, request, session, url_for
from werkzeug.exceptions import HTTPException

import ai_planner
import database
import google_calendar
from calendar_ics import generate_ics, sanitize_filename


ALLOWED_PRIORITIES = {"high", "medium", "low"}
ALLOWED_STATUSES = {"pending", "in_progress", "completed"}


def _load_dotenv(env_path: Path) -> None:
    """Load simple KEY=VALUE lines from .env if not already set in the environment."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def validate_task(data: Any) -> tuple[dict[str, Any] | None, dict[str, str]]:
    """Validate task payload and return normalized fields plus field errors."""
    if not isinstance(data, dict):
        return None, {"form": "Submit task details as a JSON object."}

    errors: dict[str, str] = {}
    title = str(data.get("title", "")).strip()

    use_legacy_date = "start_date" not in data and "task_date" in data
    date_field = "task_date" if use_legacy_date else "start_date"
    start_date = str(data.get("start_date") if "start_date" in data else data.get("task_date", "")).strip()
    due_date_raw = data.get("due_date")
    due_date = str(due_date_raw).strip() if due_date_raw is not None and str(due_date_raw).strip() else start_date

    start_time = str(data.get("start_time", "")).strip()

    use_legacy_notes = "description" not in data and "notes" in data
    desc_field = "notes" if use_legacy_notes else "description"
    description = str(data.get("description") if "description" in data else data.get("notes", "")).strip()

    priority = str(data.get("priority", "")).strip().lower()
    category = str(data.get("category", "General")).strip() or "General"
    status = str(data.get("status", "pending")).strip().lower() or "pending"

    if not title:
        errors["title"] = "Enter a task title."
    elif len(title) > 160:
        errors["title"] = "Title must be 160 characters or fewer."

    start_valid = False
    try:
        datetime.strptime(start_date, "%Y-%m-%d")
        start_valid = True
    except ValueError:
        errors[date_field] = "Choose a valid date."

    has_explicit_due = bool(due_date_raw is not None and str(due_date_raw).strip())
    if has_explicit_due or start_valid:
        try:
            datetime.strptime(due_date, "%Y-%m-%d")
            if start_valid and due_date < start_date:
                errors["due_date"] = "Due date cannot be earlier than start date."
        except ValueError:
            errors["due_date"] = "Choose a valid due date."

    try:
        datetime.strptime(start_time, "%H:%M")
    except ValueError:
        errors["start_time"] = "Choose a valid start time."

    try:
        duration = int(data.get("duration", ""))
        if duration < 5 or duration > 1440:
            errors["duration"] = "Duration must be between 5 and 1440 minutes."
    except (TypeError, ValueError):
        duration = 0
        errors["duration"] = "Enter a valid duration in minutes."

    if priority not in ALLOWED_PRIORITIES:
        errors["priority"] = "Choose high, medium, or low priority."

    if status not in ALLOWED_STATUSES:
        errors["status"] = "Choose pending, in_progress, or completed status."

    if len(category) > 60:
        errors["category"] = "Category must be 60 characters or fewer."

    try:
        reminder_raw = data.get("reminder_minutes", 15)
        reminder_minutes = int(15 if reminder_raw in (None, "") else reminder_raw)
        if reminder_minutes < 0 or reminder_minutes > 1440:
            errors["reminder_minutes"] = "Reminder must be between 0 and 1440 minutes."
    except (TypeError, ValueError):
        reminder_minutes = 15
        errors["reminder_minutes"] = "Enter a valid reminder in minutes."

    if len(description) > 2000:
        errors[desc_field] = "Notes must be 2000 characters or fewer."

    if errors:
        return None, errors

    return {
        "title": title,
        "task_date": start_date,
        "start_date": start_date,
        "due_date": due_date,
        "start_time": start_time,
        "duration": duration,
        "priority": priority,
        "category": category,
        "status": status,
        "reminder_minutes": reminder_minutes,
        "description": description,
        "notes": description,
    }, {}


def validate_calendar_event(data: Any) -> tuple[dict[str, Any] | None, dict[str, str]]:
    """Validate calendar event creation/update payload."""
    if not isinstance(data, dict):
        return None, {"form": "Submit event details as a JSON object."}

    errors: dict[str, str] = {}
    title = str(data.get("title", "")).strip()
    event_date = str(data.get("date") or data.get("start_date", "")).strip()
    start_time = str(data.get("start_time", "")).strip()
    end_time = str(data.get("end_time", "")).strip()
    description = str(data.get("description", "")).strip()
    priority = str(data.get("priority", "medium")).strip().lower() or "medium"

    if not title:
        errors["title"] = "Enter an event title."
    elif len(title) > 160:
        errors["title"] = "Title must be 160 characters or fewer."

    try:
        datetime.strptime(event_date, "%Y-%m-%d")
    except ValueError:
        errors["date"] = "Choose a valid date."

    start_valid = False
    try:
        datetime.strptime(start_time, "%H:%M")
        start_valid = True
    except ValueError:
        errors["start_time"] = "Choose a valid start time."

    if not end_time and start_valid and data.get("duration") is not None:
        try:
            dur = int(data["duration"])
            if 5 <= dur <= 1440:
                end_time = database.compute_end_time(start_time, dur)
        except (TypeError, ValueError):
            pass

    try:
        datetime.strptime(end_time, "%H:%M")
    except ValueError:
        errors["end_time"] = "Choose a valid end time."

    if priority not in ALLOWED_PRIORITIES:
        errors["priority"] = "Choose high, medium, or low priority."

    try:
        reminder_raw = data.get("reminder_minutes", 15)
        reminder_minutes = int(15 if reminder_raw in (None, "") else reminder_raw)
        if reminder_minutes < 0 or reminder_minutes > 40320:
            errors["reminder_minutes"] = "Reminder must be between 0 and 40320 minutes."
    except (TypeError, ValueError):
        reminder_minutes = 15
        errors["reminder_minutes"] = "Enter a valid reminder in minutes."

    if len(description) > 2000:
        errors["description"] = "Description must be 2000 characters or fewer."

    if errors:
        return None, errors

    return {
        "title": title,
        "date": event_date,
        "start_time": start_time,
        "end_time": end_time,
        "description": description,
        "priority": priority,
        "reminder_minutes": reminder_minutes,
    }, {}


def _compute_stats(tasks: list[dict[str, Any]]) -> dict[str, int]:
    today = date.today().isoformat()
    pending = [task for task in tasks if not task["completed"]]
    return {
        "overdue": sum((task.get("due_date") or task["task_date"]) < today for task in pending),
        "today": sum(task["start_date"] == today for task in pending),
        "upcoming": sum(task["start_date"] > today for task in pending),
        "completed": sum(task["completed"] for task in tasks),
    }


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    """Create and configure the Flask application."""
    _load_dotenv(Path(__file__).resolve().parent / ".env")
    app = Flask(__name__)
    testing = bool(test_config and test_config.get("TESTING"))
    mongo_uri = "" if testing else os.environ.get("MONGODB_URI", "").strip()
    default_db = mongo_uri or str(Path(app.instance_path) / "smart_planner.db")
    app.config.from_mapping(
        DATABASE=default_db,
        SECRET_KEY=os.environ.get("FLASK_SECRET_KEY", "smart-planner-dev-secret"),
        JSON_SORT_KEYS=False,
    )
    if test_config:
        app.config.update(test_config)
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    database.init_db(app.config["DATABASE"])

    def require_confirmation() -> Any | None:
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or body.get("confirmed") is not True:
            return jsonify({"error": "Confirm this change in the preview first."}), 400
        return None

    @app.get("/")
    def index() -> str:
        tasks = database.get_tasks(app.config["DATABASE"])
        stats = _compute_stats(tasks)
        categories = database.get_categories(app.config["DATABASE"])
        reminders = database.get_upcoming_reminders(app.config["DATABASE"])
        google_status = google_calendar.get_connection_status(app.instance_path)
        ai_status = ai_planner.get_ai_status(app.instance_path)
        return render_template(
            "index.html",
            tasks=tasks,
            stats=stats,
            categories=categories,
            reminders=reminders,
            google_status=google_status,
            ai_status=ai_status,
        )

    @app.get("/api/tasks")
    def list_tasks_api() -> Any:
        tasks = database.get_tasks(app.config["DATABASE"])
        return jsonify(
            {
                "tasks": tasks,
                "stats": _compute_stats(tasks),
                "categories": database.get_categories(app.config["DATABASE"]),
                "reminders": database.get_upcoming_reminders(app.config["DATABASE"]),
                "clashes": database.find_clashes(tasks),
            }
        )

    @app.post("/tasks")
    def add_task() -> Any:
        denied = require_confirmation()
        if denied:
            return denied
        task, errors = validate_task(request.get_json(silent=True))
        if errors:
            return jsonify({"errors": errors}), 400
        task_id = database.insert_task(app.config["DATABASE"], task or {})
        created = database.get_task(app.config["DATABASE"], task_id)
        all_tasks = database.get_tasks(app.config["DATABASE"])
        return jsonify(
            {
                "message": "Task created successfully.",
                "task": created,
                "clashes": database.find_clashes(all_tasks),
            }
        ), 201

    @app.post("/tasks/batch")
    def add_tasks_batch() -> Any:
        denied = require_confirmation()
        if denied:
            return denied
        body = request.get_json(silent=True) or {}
        raw_items = body.get("tasks")
        if not isinstance(raw_items, list) or not raw_items:
            return jsonify({"error": "Provide a non-empty list of tasks to create."}), 400

        validated: list[dict[str, Any]] = []
        for idx, raw in enumerate(raw_items):
            task, errors = validate_task(raw)
            if errors or task is None:
                return jsonify({"error": f"Task #{idx + 1} has invalid fields.", "errors": errors}), 400
            validated.append(task)

        ids = database.insert_tasks_batch(app.config["DATABASE"], validated)
        created = [database.get_task(app.config["DATABASE"], tid) for tid in ids]
        all_tasks = database.get_tasks(app.config["DATABASE"])
        return jsonify(
            {
                "message": f"{len(created)} tasks created successfully.",
                "tasks": created,
                "clashes": database.find_clashes(all_tasks),
            }
        ), 201

    @app.put("/tasks/<int:task_id>")
    def edit_task(task_id: int) -> Any:
        denied = require_confirmation()
        if denied:
            return denied
        if database.get_task(app.config["DATABASE"], task_id) is None:
            return jsonify({"error": "Task not found."}), 404
        task, errors = validate_task(request.get_json(silent=True))
        if errors:
            return jsonify({"errors": errors}), 400
        database.update_task(app.config["DATABASE"], task_id, task or {})
        updated = database.get_task(app.config["DATABASE"], task_id)
        return jsonify(
            {
                "message": "Task updated successfully.",
                "task": updated,
                "clashes": database.find_clashes(database.get_tasks(app.config["DATABASE"])),
            }
        )

    @app.post("/tasks/<int:task_id>/reschedule")
    def reschedule_single_task(task_id: int) -> Any:
        denied = require_confirmation()
        if denied:
            return denied
        existing = database.get_task(app.config["DATABASE"], task_id)
        if existing is None:
            return jsonify({"error": "Task not found."}), 404
        body = request.get_json(silent=True) or {}
        candidate = {
            **existing,
            "start_date": body.get("start_date") or body.get("date") or existing["start_date"],
            "due_date": body.get("due_date") or existing["due_date"],
            "start_time": body.get("start_time") or existing["start_time"],
            "duration": body.get("duration") if body.get("duration") is not None else existing["duration"],
        }
        if candidate["due_date"] < candidate["start_date"]:
            candidate["due_date"] = candidate["start_date"]
        validated, errors = validate_task(candidate)
        if errors or validated is None:
            return jsonify({"errors": errors}), 400

        database.reschedule_task(
            app.config["DATABASE"],
            task_id,
            validated["start_date"],
            validated["start_time"],
            validated["due_date"],
            validated["duration"],
        )
        updated = database.get_task(app.config["DATABASE"], task_id)
        return jsonify(
            {
                "message": "Task rescheduled successfully.",
                "task": updated,
                "clashes": database.find_clashes(database.get_tasks(app.config["DATABASE"])),
            }
        )

    @app.post("/tasks/reschedule-batch")
    def reschedule_batch() -> Any:
        denied = require_confirmation()
        if denied:
            return denied
        body = request.get_json(silent=True) or {}
        updates = body.get("tasks")
        if not isinstance(updates, list) or not updates:
            return jsonify({"error": "Provide a list of tasks to reschedule."}), 400

        updated_tasks: list[dict[str, Any]] = []
        for entry in updates:
            tid = entry.get("task_id") or entry.get("id")
            if tid is None:
                return jsonify({"error": "Each reschedule item must include task_id."}), 400
            existing = database.get_task(app.config["DATABASE"], int(tid))
            if existing is None:
                return jsonify({"error": f"Task {tid} not found."}), 404
            start_d = str(entry.get("start_date") or entry.get("date") or existing["start_date"])
            start_t = str(entry.get("start_time") or existing["start_time"])
            due_d = str(entry.get("due_date") or existing["due_date"])
            if due_d < start_d:
                due_d = start_d
            dur = int(entry.get("duration") if entry.get("duration") is not None else existing["duration"])
            candidate, errors = validate_task(
                {**existing, "start_date": start_d, "due_date": due_d, "start_time": start_t, "duration": dur}
            )
            if errors or candidate is None:
                return jsonify({"errors": errors}), 400
            database.reschedule_task(app.config["DATABASE"], int(tid), start_d, start_t, due_d, dur)
            res = database.get_task(app.config["DATABASE"], int(tid))
            if res:
                updated_tasks.append(res)

        return jsonify(
            {
                "message": f"Rescheduled {len(updated_tasks)} task(s) successfully.",
                "tasks": updated_tasks,
                "clashes": database.find_clashes(database.get_tasks(app.config["DATABASE"])),
            }
        )

    @app.delete("/tasks/<int:task_id>")
    def remove_task(task_id: int) -> Any:
        denied = require_confirmation()
        if denied:
            return denied
        if not database.delete_task(app.config["DATABASE"], task_id):
            return jsonify({"error": "Task not found."}), 404
        return jsonify({"message": "Task deleted."})

    @app.post("/tasks/<int:task_id>/complete")
    def mark_complete(task_id: int) -> Any:
        denied = require_confirmation()
        if denied:
            return denied
        if not database.complete_task(app.config["DATABASE"], task_id):
            return jsonify({"error": "Task not found or already completed."}), 404
        return jsonify({"message": "Task marked complete.", "task": database.get_task(app.config["DATABASE"], task_id)})

    # ── Google Calendar Integration Routes ─────────────────────────────────────

    @app.get("/calendar/events")
    def get_calendar_events() -> Any:
        status = google_calendar.get_connection_status(app.instance_path)
        start = request.args.get("start") or (date.today() - timedelta(days=7)).isoformat()
        end = request.args.get("end") or (date.today() + timedelta(days=30)).isoformat()
        if not status["connected"]:
            return jsonify({"status": status, "events": []})
        try:
            events = google_calendar.list_events(app.instance_path, start, end)
            return jsonify({"status": status, "events": events})
        except google_calendar.GoogleCalendarError as exc:
            return jsonify({"status": status, "events": [], "error": str(exc)}), exc.status_code

    @app.post("/calendar/events")
    def create_calendar_event() -> Any:
        denied = require_confirmation()
        if denied:
            return denied
        event_data, errors = validate_calendar_event(request.get_json(silent=True))
        if errors or event_data is None:
            return jsonify({"errors": errors}), 400
        try:
            created = google_calendar.create_event(app.instance_path, event_data)
            return jsonify({"message": "Google Calendar event created.", "event": created}), 201
        except google_calendar.GoogleCalendarError as exc:
            return jsonify({"error": str(exc)}), exc.status_code

    @app.put("/calendar/events/<event_id>")
    def update_calendar_event(event_id: str) -> Any:
        denied = require_confirmation()
        if denied:
            return denied
        event_data, errors = validate_calendar_event(request.get_json(silent=True))
        if errors or event_data is None:
            return jsonify({"errors": errors}), 400
        try:
            updated = google_calendar.update_event(app.instance_path, event_id, event_data)
            return jsonify({"message": "Google Calendar event updated.", "event": updated})
        except google_calendar.GoogleCalendarError as exc:
            return jsonify({"error": str(exc)}), exc.status_code

    @app.delete("/calendar/events/<event_id>")
    def delete_calendar_event(event_id: str) -> Any:
        denied = require_confirmation()
        if denied:
            return denied
        try:
            google_calendar.delete_event(app.instance_path, event_id)
            return jsonify({"message": "Google Calendar event deleted."})
        except google_calendar.GoogleCalendarError as exc:
            return jsonify({"error": str(exc)}), exc.status_code

    @app.post("/tasks/<int:task_id>/sync-calendar")
    def sync_task_to_calendar(task_id: int) -> Any:
        denied = require_confirmation()
        if denied:
            return denied
        task = database.get_task(app.config["DATABASE"], task_id)
        if task is None:
            return jsonify({"error": "Task not found."}), 404
        body = request.get_json(silent=True) or {}
        event_payload = {
            "title": body.get("title") or task["title"],
            "date": body.get("date") or task["start_date"],
            "start_time": body.get("start_time") or task["start_time"],
            "end_time": body.get("end_time") or task["end_time"],
            "description": body.get("description") if body.get("description") is not None else task["description"],
            "priority": body.get("priority") or task["priority"],
            "reminder_minutes": body.get("reminder_minutes") if body.get("reminder_minutes") is not None else task["reminder_minutes"],
        }
        validated, errors = validate_calendar_event(event_payload)
        if errors or validated is None:
            return jsonify({"errors": errors}), 400
        try:
            if task.get("google_event_id"):
                event = google_calendar.update_event(app.instance_path, str(task["google_event_id"]), validated)
                msg = "Task synchronized (updated) on Google Calendar."
            else:
                event = google_calendar.create_event(app.instance_path, validated)
                database.set_google_event_id(app.config["DATABASE"], task_id, event["id"])
                msg = "Task synchronized to Google Calendar."
            return jsonify({"message": msg, "event": event, "task": database.get_task(app.config["DATABASE"], task_id)})
        except google_calendar.GoogleCalendarError as exc:
            return jsonify({"error": str(exc)}), exc.status_code

    # ── AI Proposal Route (Read-Only / Never Mutates) ──────────────────────────

    @app.post("/ai/propose")
    def ai_propose() -> Any:
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not str(body.get("prompt", "")).strip():
            return jsonify({"error": "Enter a goal or request for the AI assistant."}), 400
        existing_tasks = database.get_tasks(app.config["DATABASE"])
        proposal = ai_planner.generate_proposal(
            app.instance_path,
            prompt=str(body["prompt"]).strip(),
            existing_tasks=existing_tasks,
            mode=str(body.get("mode", "auto")),
            category=str(body.get("category", "")),
            start_date_str=str(body.get("start_date", "")),
            due_date_str=str(body.get("due_date", "")),
        )
        return jsonify({"proposal": proposal})

    # ── Integration & Auth Configuration Routes ────────────────────────────────

    @app.get("/integrations/status")
    def integrations_status() -> Any:
        return jsonify(
            {
                "database": "MongoDB Atlas" if database.is_mongo_target(app.config["DATABASE"]) else "SQLite",
                "google": google_calendar.get_connection_status(app.instance_path),
                "ai": ai_planner.get_ai_status(app.instance_path),
            }
        )

    @app.post("/integrations/google-credentials")
    def save_google_credentials() -> Any:
        body = request.get_json(silent=True) or {}
        client_id = str(body.get("client_id", "")).strip()
        client_secret = str(body.get("client_secret", "")).strip()
        redirect_uri = str(body.get("redirect_uri", "")).strip()
        if not client_id or not client_secret:
            return jsonify({"error": "Both Client ID and Client Secret are required."}), 400
        google_calendar.save_client_credentials(app.instance_path, client_id, client_secret, redirect_uri)
        return jsonify(
            {
                "message": "Google OAuth credentials saved.",
                "status": google_calendar.get_connection_status(app.instance_path),
            }
        )

    @app.post("/integrations/ai-config")
    def save_ai_settings() -> Any:
        body = request.get_json(silent=True) or {}
        api_key = str(body.get("gemini_api_key", "")).strip()
        model = str(body.get("model", ai_planner.DEFAULT_GEMINI_MODEL)).strip()
        ai_planner.save_ai_config(app.instance_path, api_key, model)
        return jsonify(
            {
                "message": "AI settings saved.",
                "status": ai_planner.get_ai_status(app.instance_path),
            }
        )

    @app.get("/auth/google/start")
    def google_auth_start() -> Any:
        state = secrets.token_urlsafe(24)
        session["google_oauth_state"] = state
        redirect_uri = url_for("google_auth_callback", _external=True)
        try:
            auth_url = google_calendar.build_auth_url(app.instance_path, redirect_uri, state)
            return redirect(auth_url)
        except google_calendar.GoogleCalendarError as exc:
            return jsonify({"error": str(exc)}), exc.status_code

    @app.get("/auth/google/callback")
    def google_auth_callback() -> Any:
        error = request.args.get("error")
        if error:
            return redirect(url_for("index", google_error=error))
        expected_state = session.pop("google_oauth_state", None)
        state = request.args.get("state")
        code = request.args.get("code", "")
        if not expected_state or state != expected_state or not code:
            return redirect(url_for("index", google_error="Invalid OAuth state or missing authorization code."))
        redirect_uri = url_for("google_auth_callback", _external=True)
        try:
            google_calendar.exchange_code_for_token(app.instance_path, code, redirect_uri)
            return redirect(url_for("index", google_connected="1"))
        except google_calendar.GoogleCalendarError as exc:
            return redirect(url_for("index", google_error=str(exc)))

    @app.post("/auth/google/disconnect")
    def google_auth_disconnect() -> Any:
        google_calendar.disconnect(app.instance_path)
        return jsonify(
            {
                "message": "Disconnected from Google Calendar.",
                "status": google_calendar.get_connection_status(app.instance_path),
            }
        )

    # ── iCalendar (.ics) Export Routes ─────────────────────────────────────────

    def export_response(tasks: list[dict[str, Any]], filename: str) -> Any:
        content = generate_ics(tasks)
        response = make_response(content)
        response.headers["Content-Type"] = "text/calendar; charset=utf-8"
        response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    @app.get("/export/<int:task_id>")
    def export_task(task_id: int) -> Any:
        if request.args.get("confirmed") != "1":
            return jsonify({"error": "Confirm event preparation in the preview first."}), 400
        task = database.get_task(app.config["DATABASE"], task_id)
        if task is None:
            return jsonify({"error": "Task not found."}), 404
        filename = f"{sanitize_filename(task['title'])}.ics"
        return export_response([task], filename)

    @app.get("/export/all")
    def export_all() -> Any:
        if request.args.get("confirmed") != "1":
            return jsonify({"error": "Confirm export in the preview first."}), 400
        tasks = [
            task
            for task in database.get_tasks(app.config["DATABASE"])
            if not task["completed"]
        ]
        return export_response(tasks, "smart-planner-pending.ics")

    @app.errorhandler(HTTPException)
    def handle_http_error(error: HTTPException) -> Any:
        return jsonify({"error": error.description}), error.code

    @app.errorhandler(Exception)
    def handle_unexpected_error(error: Exception) -> Any:
        app.logger.exception("Unhandled application error", exc_info=error)
        return jsonify({"error": "Something went wrong. Please try again."}), 500

    return app


app = create_app()


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
