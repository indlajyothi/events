"""Persistence helpers for Smart Task Planner (MongoDB Atlas or SQLite)."""

from __future__ import annotations

import os
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

try:
    from pymongo import MongoClient, ReturnDocument
except ImportError:  # pragma: no cover - pymongo is optional when running SQLite-only
    MongoClient = None  # type: ignore[assignment]
    ReturnDocument = None  # type: ignore[assignment]


PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2}
ALLOWED_STATUSES = {"pending", "in_progress", "completed"}

_MONGO_CLIENTS: dict[str, Any] = {}


def is_mongo_target(db_target: str | Path) -> bool:
    """Return True when the database target is a MongoDB connection URI."""
    target = str(db_target).strip()
    return target.startswith("mongodb://") or target.startswith("mongodb+srv://")


def _get_mongo_db(uri: str):
    if MongoClient is None:
        raise RuntimeError("pymongo is required for MongoDB connections. Run: pip install pymongo dnspython")
    client = _MONGO_CLIENTS.get(uri)
    if client is None:
        client = MongoClient(uri, serverSelectionTimeoutMS=8000)
        _MONGO_CLIENTS[uri] = client
    db_name = os.environ.get("MONGODB_DB", "smart_planner").strip() or "smart_planner"
    return client[db_name]


def _next_mongo_task_id(db) -> int:
    doc = db.counters.find_one_and_update(
        {"_id": "tasks"},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return int(doc["seq"])


def _seed_sample_records() -> list[tuple[Any, ...]]:
    today = date.today()
    return [
        (
            "Review weekly goals",
            today.isoformat(),
            today.isoformat(),
            "09:00",
            45,
            "high",
            "Planning",
            "pending",
            15,
            "Choose the week's top priorities and block focus time.",
        ),
        (
            "Prepare project update",
            today.isoformat(),
            (today + timedelta(days=1)).isoformat(),
            "13:30",
            60,
            "medium",
            "Work",
            "in_progress",
            30,
            "Collect sprint progress, metrics, and blockers.",
        ),
        (
            "Plan next week's schedule",
            (today + timedelta(days=2)).isoformat(),
            (today + timedelta(days=2)).isoformat(),
            "10:00",
            30,
            "low",
            "Personal",
            "pending",
            15,
            "Review upcoming commitments and balance daily workload.",
        ),
    ]


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open a row-mapped SQLite connection."""
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _existing_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    rows = connection.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(row["name"]) for row in rows}


def _migrate_tasks_table(connection: sqlite3.Connection) -> None:
    """Add any new task columns to older SQLite databases without losing existing data."""
    cols = _existing_columns(connection, "tasks")
    migrations: list[tuple[str, str]] = [
        ("description", "TEXT NOT NULL DEFAULT ''"),
        ("start_date", "TEXT NOT NULL DEFAULT ''"),
        ("due_date", "TEXT NOT NULL DEFAULT ''"),
        ("category", "TEXT NOT NULL DEFAULT 'General'"),
        ("status", "TEXT NOT NULL DEFAULT 'pending'"),
        ("reminder_minutes", "INTEGER NOT NULL DEFAULT 15"),
        ("google_event_id", "TEXT"),
    ]
    for column, definition in migrations:
        if column not in cols:
            connection.execute(f"ALTER TABLE tasks ADD COLUMN {column} {definition}")

    connection.execute(
        "UPDATE tasks SET description = notes WHERE (description IS NULL OR description = '') AND notes != ''"
    )
    connection.execute(
        "UPDATE tasks SET start_date = task_date WHERE start_date IS NULL OR start_date = ''"
    )
    connection.execute(
        "UPDATE tasks SET due_date = task_date WHERE due_date IS NULL OR due_date = ''"
    )
    connection.execute(
        "UPDATE tasks SET status = CASE WHEN completed = 1 THEN 'completed' ELSE 'pending' END "
        "WHERE status IS NULL OR status = '' OR (completed = 1 AND status != 'completed')"
    )


def init_db(db_path: str | Path) -> None:
    """Initialize MongoDB collections or SQLite tables and seed sample data if empty."""
    if is_mongo_target(db_path):
        db = _get_mongo_db(str(db_path))
        db.tasks.create_index("id", unique=True)
        if db.tasks.count_documents({}) == 0:
            stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
            docs = []
            for title, start_d, due_d, start_t, dur, prio, cat, status, rem, desc in _seed_sample_records():
                tid = _next_mongo_task_id(db)
                docs.append(
                    {
                        "id": tid,
                        "title": title,
                        "task_date": start_d,
                        "start_date": start_d,
                        "due_date": due_d,
                        "start_time": start_t,
                        "duration": dur,
                        "priority": prio,
                        "category": cat,
                        "status": status,
                        "reminder_minutes": rem,
                        "google_event_id": None,
                        "description": desc,
                        "notes": desc,
                        "completed": status == "completed",
                        "created_at": stamp,
                    }
                )
            if docs:
                db.tasks.insert_many(docs)
        return

    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                task_date TEXT NOT NULL,
                start_date TEXT NOT NULL DEFAULT '',
                due_date TEXT NOT NULL DEFAULT '',
                start_time TEXT NOT NULL,
                duration INTEGER NOT NULL,
                priority TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'General',
                status TEXT NOT NULL DEFAULT 'pending',
                reminder_minutes INTEGER NOT NULL DEFAULT 15,
                google_event_id TEXT,
                description TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                completed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        _migrate_tasks_table(connection)

        count = connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        if count == 0:
            stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
            connection.executemany(
                """
                INSERT INTO tasks (
                    title, task_date, start_date, due_date, start_time, duration,
                    priority, category, status, reminder_minutes, description, notes,
                    completed, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                [
                    (
                        title,
                        start_d,
                        start_d,
                        due_d,
                        start_t,
                        dur,
                        prio,
                        cat,
                        status,
                        rem,
                        desc,
                        desc,
                        stamp,
                    )
                    for title, start_d, due_d, start_t, dur, prio, cat, status, rem, desc in _seed_sample_records()
                ],
            )


def compute_end_time(start_time: str, duration_minutes: int) -> str:
    """Compute HH:MM end time given HH:MM start time and duration in minutes."""
    start_dt = datetime.combine(date.today(), time.fromisoformat(start_time))
    end_dt = start_dt + timedelta(minutes=int(duration_minutes))
    return end_dt.strftime("%H:%M")


def _normalize_row_dict(raw: dict[str, Any]) -> dict[str, Any]:
    task = {k: v for k, v in raw.items() if k != "_id"}
    status = str(task.get("status") or ("completed" if task.get("completed") else "pending"))
    if task.get("completed") and status != "completed":
        status = "completed"
    completed = status == "completed"
    start_date = task.get("start_date") or task.get("task_date", "")
    due_date = task.get("due_date") or start_date
    description = task.get("description") if task.get("description") is not None else task.get("notes", "")
    if not description and task.get("notes"):
        description = task["notes"]

    task["id"] = int(task["id"])
    task["status"] = status
    task["completed"] = completed
    task["start_date"] = start_date
    task["task_date"] = start_date
    task["due_date"] = due_date
    task["description"] = description
    task["notes"] = description
    task["category"] = task.get("category") or "General"
    task["reminder_minutes"] = int(task.get("reminder_minutes") if task.get("reminder_minutes") is not None else 15)
    task["end_time"] = compute_end_time(str(task["start_time"]), int(task["duration"]))
    return task


def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Convert a SQLite task row to the public API dictionary shape."""
    return _normalize_row_dict(dict(row))


def get_tasks(db_path: str | Path) -> list[dict[str, Any]]:
    """Return all tasks sorted by status, priority, deadline, and start time."""
    if is_mongo_target(db_path):
        db = _get_mongo_db(str(db_path))
        docs = db.tasks.find({}, {"_id": 0})
        return sort_tasks([_normalize_row_dict(doc) for doc in docs])

    with connect(db_path) as connection:
        rows = connection.execute("SELECT * FROM tasks").fetchall()
    return sort_tasks([row_to_dict(row) for row in rows])


def get_task(db_path: str | Path, task_id: int) -> dict[str, Any] | None:
    """Return one task by ID, or None if missing."""
    if is_mongo_target(db_path):
        db = _get_mongo_db(str(db_path))
        doc = db.tasks.find_one({"id": int(task_id)}, {"_id": 0})
        return _normalize_row_dict(doc) if doc else None

    with connect(db_path) as connection:
        row = connection.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return row_to_dict(row) if row else None


def get_categories(db_path: str | Path) -> list[str]:
    """Return sorted distinct project categories."""
    if is_mongo_target(db_path):
        db = _get_mongo_db(str(db_path))
        raw = [str(c) for c in db.tasks.distinct("category") if c]
        return sorted(raw, key=str.lower) or ["General"]

    with connect(db_path) as connection:
        rows = connection.execute(
            "SELECT DISTINCT category FROM tasks WHERE category != '' ORDER BY LOWER(category)"
        ).fetchall()
    categories = [str(row["category"]) for row in rows]
    return categories or ["General"]


def sort_tasks(tasks: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort tasks: active before completed, then priority, deadline, and chronological start."""
    return sorted(
        tasks,
        key=lambda task: (
            bool(task.get("completed", False) or task.get("status") == "completed"),
            PRIORITY_ORDER.get(str(task.get("priority", "")), 99),
            str(task.get("due_date") or task.get("start_date") or task.get("task_date", "")),
            str(task.get("start_date") or task.get("task_date", "")),
            str(task.get("start_time", "")),
        ),
    )


def find_clashes(tasks: Iterable[dict[str, Any]]) -> list[dict[str, str]]:
    """Find overlapping pending/in-progress tasks by comparing active time intervals."""
    scheduled = [
        task
        for task in tasks
        if not task.get("completed") and task.get("status") != "completed"
    ]
    scheduled.sort(
        key=lambda task: (
            str(task.get("start_date") or task.get("task_date", "")),
            str(task.get("start_time", "")),
        )
    )
    clashes: list[dict[str, str]] = []
    active: dict[str, Any] | None = None
    active_end: datetime | None = None

    for task in scheduled:
        task_day = str(task.get("start_date") or task.get("task_date"))
        start = datetime.combine(
            date.fromisoformat(task_day),
            time.fromisoformat(str(task["start_time"])),
        )
        end = start + timedelta(minutes=int(task["duration"]))
        if active is not None and active_end is not None and start < active_end:
            clashes.append({"first": str(active["title"]), "second": str(task["title"])})
        if active_end is None or end > active_end:
            active = task
            active_end = end
        elif start >= active_end:
            active = task
            active_end = end
    return clashes


def _normalize_task_payload(task: dict[str, Any]) -> tuple[Any, ...]:
    start_date = str(task.get("start_date") or task.get("task_date", ""))
    due_date = str(task.get("due_date") or start_date)
    description = str(task.get("description") if task.get("description") is not None else task.get("notes", ""))
    status = str(task.get("status") or "pending")
    if status not in ALLOWED_STATUSES:
        status = "pending"
    completed = 1 if status == "completed" else 0
    category = str(task.get("category") or "General")
    reminder_minutes = int(task.get("reminder_minutes") if task.get("reminder_minutes") is not None else 15)
    return (
        str(task["title"]),
        start_date,
        start_date,
        due_date,
        str(task["start_time"]),
        int(task["duration"]),
        str(task["priority"]),
        category,
        status,
        reminder_minutes,
        description,
        description,
        completed,
    )


def _mongo_doc_from_payload(task: dict[str, Any], task_id: int, stamp: str) -> dict[str, Any]:
    (
        title,
        task_date,
        start_date,
        due_date,
        start_time,
        duration,
        priority,
        category,
        status,
        reminder_minutes,
        description,
        notes,
        completed_int,
    ) = _normalize_task_payload(task)
    return {
        "id": task_id,
        "title": title,
        "task_date": task_date,
        "start_date": start_date,
        "due_date": due_date,
        "start_time": start_time,
        "duration": duration,
        "priority": priority,
        "category": category,
        "status": status,
        "reminder_minutes": reminder_minutes,
        "google_event_id": task.get("google_event_id"),
        "description": description,
        "notes": notes,
        "completed": bool(completed_int),
        "created_at": stamp,
    }


def insert_task(db_path: str | Path, task: dict[str, Any]) -> int:
    """Insert a validated task and return its identifier."""
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if is_mongo_target(db_path):
        db = _get_mongo_db(str(db_path))
        tid = _next_mongo_task_id(db)
        doc = _mongo_doc_from_payload(task, tid, stamp)
        db.tasks.insert_one(doc)
        return tid

    values = _normalize_task_payload(task)
    with connect(db_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO tasks (
                title, task_date, start_date, due_date, start_time, duration,
                priority, category, status, reminder_minutes, description, notes,
                completed, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (*values, stamp),
        )
        return int(cursor.lastrowid)


def insert_tasks_batch(db_path: str | Path, tasks: Iterable[dict[str, Any]]) -> list[int]:
    """Insert multiple validated tasks in a batch."""
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    task_list = list(tasks)
    if is_mongo_target(db_path):
        db = _get_mongo_db(str(db_path))
        docs = []
        ids = []
        for task in task_list:
            tid = _next_mongo_task_id(db)
            ids.append(tid)
            docs.append(_mongo_doc_from_payload(task, tid, stamp))
        if docs:
            db.tasks.insert_many(docs)
        return ids

    rows = [(*_normalize_task_payload(task), stamp) for task in task_list]
    inserted_ids: list[int] = []
    with connect(db_path) as connection:
        for row in rows:
            cursor = connection.execute(
                """
                INSERT INTO tasks (
                    title, task_date, start_date, due_date, start_time, duration,
                    priority, category, status, reminder_minutes, description, notes,
                    completed, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                row,
            )
            inserted_ids.append(int(cursor.lastrowid))
    return inserted_ids


def update_task(db_path: str | Path, task_id: int, task: dict[str, Any]) -> bool:
    """Update an existing task."""
    values = _normalize_task_payload(task)
    if is_mongo_target(db_path):
        db = _get_mongo_db(str(db_path))
        (
            title,
            task_date,
            start_date,
            due_date,
            start_time,
            duration,
            priority,
            category,
            status,
            reminder_minutes,
            description,
            notes,
            completed_int,
        ) = values
        result = db.tasks.update_one(
            {"id": int(task_id)},
            {
                "$set": {
                    "title": title,
                    "task_date": task_date,
                    "start_date": start_date,
                    "due_date": due_date,
                    "start_time": start_time,
                    "duration": duration,
                    "priority": priority,
                    "category": category,
                    "status": status,
                    "reminder_minutes": reminder_minutes,
                    "description": description,
                    "notes": notes,
                    "completed": bool(completed_int),
                }
            },
        )
        return result.matched_count > 0

    with connect(db_path) as connection:
        cursor = connection.execute(
            """
            UPDATE tasks
            SET title = ?, task_date = ?, start_date = ?, due_date = ?,
                start_time = ?, duration = ?, priority = ?, category = ?,
                status = ?, reminder_minutes = ?, description = ?, notes = ?,
                completed = ?
            WHERE id = ?
            """,
            (*values, task_id),
        )
        return cursor.rowcount > 0


def reschedule_task(
    db_path: str | Path,
    task_id: int,
    start_date: str,
    start_time: str,
    due_date: str | None = None,
    duration: int | None = None,
) -> bool:
    """Reschedule an existing task's date, time, optional due date, and optional duration."""
    existing = get_task(db_path, task_id)
    if existing is None:
        return False
    new_due = due_date or existing["due_date"]
    if new_due < start_date:
        new_due = start_date
    new_duration = int(duration) if duration is not None else int(existing["duration"])

    if is_mongo_target(db_path):
        db = _get_mongo_db(str(db_path))
        result = db.tasks.update_one(
            {"id": int(task_id)},
            {
                "$set": {
                    "task_date": start_date,
                    "start_date": start_date,
                    "due_date": new_due,
                    "start_time": start_time,
                    "duration": new_duration,
                }
            },
        )
        return result.matched_count > 0

    with connect(db_path) as connection:
        cursor = connection.execute(
            """
            UPDATE tasks
            SET task_date = ?, start_date = ?, due_date = ?, start_time = ?, duration = ?
            WHERE id = ?
            """,
            (start_date, start_date, new_due, start_time, new_duration, task_id),
        )
        return cursor.rowcount > 0


def set_google_event_id(db_path: str | Path, task_id: int, google_event_id: str | None) -> bool:
    """Associate or clear a Google Calendar event ID on a task."""
    if is_mongo_target(db_path):
        db = _get_mongo_db(str(db_path))
        result = db.tasks.update_one(
            {"id": int(task_id)},
            {"$set": {"google_event_id": google_event_id}},
        )
        return result.matched_count > 0

    with connect(db_path) as connection:
        cursor = connection.execute(
            "UPDATE tasks SET google_event_id = ? WHERE id = ?",
            (google_event_id, task_id),
        )
        return cursor.rowcount > 0


def delete_task(db_path: str | Path, task_id: int) -> bool:
    """Delete an existing task."""
    if is_mongo_target(db_path):
        db = _get_mongo_db(str(db_path))
        result = db.tasks.delete_one({"id": int(task_id)})
        return result.deleted_count > 0

    with connect(db_path) as connection:
        cursor = connection.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        return cursor.rowcount > 0


def complete_task(db_path: str | Path, task_id: int) -> bool:
    """Mark an existing task as completed."""
    if is_mongo_target(db_path):
        db = _get_mongo_db(str(db_path))
        result = db.tasks.update_one(
            {"id": int(task_id), "completed": False},
            {"$set": {"completed": True, "status": "completed"}},
        )
        return result.modified_count > 0

    with connect(db_path) as connection:
        cursor = connection.execute(
            "UPDATE tasks SET completed = 1, status = 'completed' WHERE id = ? AND completed = 0",
            (task_id,),
        )
        return cursor.rowcount > 0


def get_upcoming_reminders(
    db_path: str | Path, now: datetime | None = None, horizon_hours: int = 24
) -> list[dict[str, Any]]:
    """Return pending tasks starting or due within the next `horizon_hours` or overdue."""
    current = now or datetime.now()
    today_iso = current.date().isoformat()
    cutoff = current + timedelta(hours=horizon_hours)
    reminders: list[dict[str, Any]] = []

    for task in get_tasks(db_path):
        if task["completed"]:
            continue
        start_dt = datetime.combine(
            date.fromisoformat(task["start_date"]),
            time.fromisoformat(task["start_time"]),
        )
        due_iso = task["due_date"]
        if due_iso < today_iso:
            reminders.append({**task, "reminder_type": "overdue"})
        elif current - timedelta(minutes=int(task["duration"])) <= start_dt <= cutoff:
            minutes_until = int((start_dt - current).total_seconds() // 60)
            reminders.append(
                {
                    **task,
                    "reminder_type": "starting_soon" if minutes_until <= int(task["reminder_minutes"]) else "upcoming",
                    "minutes_until": minutes_until,
                }
            )
    return reminders
