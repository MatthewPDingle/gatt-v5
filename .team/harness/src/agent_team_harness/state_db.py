from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator

from .locks import file_lock
from .paths import TeamPaths

SCHEMA_VERSION = 1
TASKS_MIRROR_SIGNATURE_KEY = "tasks_mirror_signature"
EVENTS_MIRROR_SIGNATURE_KEY = "events_mirror_signature"


def ensure_state_db(paths: TeamPaths) -> None:
    with _connect(paths):
        return


@contextmanager
def read_connection(paths: TeamPaths) -> Iterator[sqlite3.Connection]:
    conn = _connect(paths)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def write_connection(paths: TeamPaths) -> Iterator[sqlite3.Connection]:
    conn = _connect(paths)
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def append_event_mirror(paths: TeamPaths, event: dict[str, Any]) -> None:
    paths.runtime_dir.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, separators=(",", ":"), sort_keys=True) + "\n"
    with file_lock(paths.event_lock):
        with paths.event_log.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
    _update_mirror_signature(paths, EVENTS_MIRROR_SIGNATURE_KEY, _mirror_signature(paths.event_log))


def write_tasks_mirror(paths: TeamPaths) -> None:
    with read_connection(paths) as conn:
        next_task_number = int(_meta_value(conn, "next_task_number", "1"))
        payload = {
            "meta": {"next_task_number": next_task_number},
            "tasks": _load_all_tasks(conn),
        }
    paths.planning_dir.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    with file_lock(paths.tasks_lock):
        paths.tasks_file.write_text(text, encoding="utf-8")
    _update_mirror_signature(paths, TASKS_MIRROR_SIGNATURE_KEY, _mirror_signature(paths.tasks_file))


def replace_tasks_state(paths: TeamPaths, *, doc: dict[str, Any]) -> None:
    meta_raw = doc.get("meta")
    tasks_raw = doc.get("tasks")
    if not isinstance(meta_raw, dict):
        raise ValueError("tasks doc meta must be an object")
    if not isinstance(tasks_raw, list):
        raise ValueError("tasks doc tasks must be a list")
    next_task_number = int(meta_raw.get("next_task_number", 1))
    with write_connection(paths) as conn:
        conn.execute("DELETE FROM tasks")
        conn.execute("DELETE FROM meta WHERE key = ?", ("next_task_number",))
        conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?)",
            ("next_task_number", str(max(1, next_task_number))),
        )
        for task in tasks_raw:
            if not isinstance(task, dict):
                continue
            _upsert_task(conn, task)
    write_tasks_mirror(paths)


def load_all_events(conn: sqlite3.Connection, *, limit: int | None = None) -> list[dict[str, Any]]:
    sql = "SELECT event_json FROM events ORDER BY seq ASC"
    params: tuple[Any, ...] = ()
    if limit is not None and limit >= 0:
        sql = (
            "SELECT event_json FROM ("
            "SELECT seq, event_json FROM events ORDER BY seq DESC LIMIT ?"
            ") ORDER BY seq ASC"
        )
        params = (int(limit),)
    rows = conn.execute(sql, params).fetchall()
    events: list[dict[str, Any]] = []
    for row in rows:
        parsed = _parse_json_object(row["event_json"])
        if parsed is not None:
            events.append(parsed)
    return events


def load_all_tasks(conn: sqlite3.Connection, *, state: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT task_json FROM tasks"
    params: tuple[Any, ...] = ()
    if state is not None:
        sql += " WHERE state = ?"
        params = (state,)
    sql += " ORDER BY task_id ASC"
    rows = conn.execute(sql, params).fetchall()
    tasks: list[dict[str, Any]] = []
    for row in rows:
        parsed = _parse_json_object(row["task_json"])
        if parsed is not None:
            tasks.append(parsed)
    return tasks


def load_task(conn: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT task_json FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
    if row is None:
        raise KeyError(f"task not found: {task_id}")
    parsed = _parse_json_object(row["task_json"])
    if parsed is None:
        raise ValueError(f"invalid task payload for {task_id}")
    return parsed


def next_task_number(conn: sqlite3.Connection) -> int:
    return int(_meta_value(conn, "next_task_number", "1"))


def set_next_task_number(conn: sqlite3.Connection, value: int) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        ("next_task_number", str(int(value))),
    )


def upsert_task(conn: sqlite3.Connection, task: dict[str, Any]) -> None:
    _upsert_task(conn, task)


def delete_all_events(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM events")


def _connect(paths: TeamPaths) -> sqlite3.Connection:
    return _open_connection(paths, reconcile_legacy_state=True)


def _connect_raw(paths: TeamPaths) -> sqlite3.Connection:
    return _open_connection(paths, reconcile_legacy_state=False)


def _open_connection(paths: TeamPaths, *, reconcile_legacy_state: bool) -> sqlite3.Connection:
    paths.runtime_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(paths.state_db_file), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=30000")
    _ensure_schema(conn)
    if reconcile_legacy_state:
        _bootstrap_legacy_state(paths, conn)
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS tasks (
            task_id TEXT PRIMARY KEY,
            state TEXT NOT NULL,
            role TEXT NOT NULL,
            assigned_role TEXT,
            created_at TEXT,
            updated_at TEXT,
            task_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL UNIQUE,
            timestamp TEXT NOT NULL,
            event_type TEXT NOT NULL,
            role TEXT NOT NULL,
            task_id TEXT,
            cycle_id TEXT,
            event_json TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(state);
        CREATE INDEX IF NOT EXISTS idx_tasks_role_state ON tasks(role, state);
        CREATE INDEX IF NOT EXISTS idx_tasks_assigned_role_state ON tasks(assigned_role, state);
        CREATE INDEX IF NOT EXISTS idx_events_timestamp ON events(timestamp);
        CREATE INDEX IF NOT EXISTS idx_events_role_timestamp ON events(role, timestamp);
        CREATE INDEX IF NOT EXISTS idx_events_task_timestamp ON events(task_id, timestamp);
        """
    )
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO NOTHING",
        ("schema_version", str(SCHEMA_VERSION)),
    )
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO NOTHING",
        ("next_task_number", "1"),
    )


def _bootstrap_legacy_state(paths: TeamPaths, conn: sqlite3.Connection) -> None:
    _reconcile_tasks_mirror(paths, conn)
    _reconcile_events_mirror(paths, conn)


def _row_count(conn: sqlite3.Connection, table: str) -> int:
    row = conn.execute(f"SELECT COUNT(*) AS count FROM {table}").fetchone()
    return int(row["count"]) if row is not None else 0


def _meta_value(conn: sqlite3.Connection, key: str, default: str) -> str:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    return str(row["value"])


def _set_meta_value(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def _upsert_task(conn: sqlite3.Connection, task: dict[str, Any]) -> None:
    task_id = str(task.get("id") or "").strip()
    if not task_id:
        raise ValueError("task id cannot be empty")
    state = str(task.get("state") or "todo").strip() or "todo"
    role = str(task.get("role") or "").strip()
    if not role:
        raise ValueError(f"task role cannot be empty: {task_id}")
    assigned_role = str(task.get("assigned_role") or "").strip() or None
    created_at = str(task.get("created_at") or "").strip() or None
    updated_at = str(task.get("updated_at") or "").strip() or None
    conn.execute(
        """
        INSERT INTO tasks(task_id, state, role, assigned_role, created_at, updated_at, task_json)
        VALUES(?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(task_id) DO UPDATE SET
            state = excluded.state,
            role = excluded.role,
            assigned_role = excluded.assigned_role,
            created_at = excluded.created_at,
            updated_at = excluded.updated_at,
            task_json = excluded.task_json
        """,
        (
            task_id,
            state,
            role,
            assigned_role,
            created_at,
            updated_at,
            json.dumps(task, sort_keys=True),
        ),
    )


def insert_event(conn: sqlite3.Connection, event: dict[str, Any]) -> None:
    _insert_event(conn, event)


def _insert_event(conn: sqlite3.Connection, event: dict[str, Any]) -> None:
    event_id = str(event.get("event_id") or "").strip()
    timestamp = str(event.get("timestamp") or "").strip()
    event_type = str(event.get("event_type") or "").strip()
    role = str(event.get("role") or "").strip()
    task_id = str(event.get("task_id") or "").strip() or None
    cycle_id = str(event.get("cycle_id") or "").strip() or None
    if not event_id or not timestamp or not event_type or not role:
        raise ValueError("event is missing required fields")
    conn.execute(
        """
        INSERT OR IGNORE INTO events(event_id, timestamp, event_type, role, task_id, cycle_id, event_json)
        VALUES(?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event_id,
            timestamp,
            event_type,
            role,
            task_id,
            cycle_id,
            json.dumps(event, sort_keys=True),
        ),
    )


def _load_all_tasks(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return load_all_tasks(conn)


def _parse_json_object(raw: str) -> dict[str, Any] | None:
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(loaded, dict):
        return None
    return loaded


def _mirror_signature(path: Any) -> str:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return ""
    return f"{stat.st_mtime_ns}:{stat.st_size}"


def _update_mirror_signature(paths: TeamPaths, key: str, signature: str) -> None:
    conn = _connect_raw(paths)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _set_meta_value(conn, key, signature)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _reconcile_tasks_mirror(paths: TeamPaths, conn: sqlite3.Connection) -> None:
    if not paths.tasks_file.exists():
        return
    signature = _mirror_signature(paths.tasks_file)
    if not signature:
        return
    existing_count = _row_count(conn, "tasks")
    if existing_count > 0 and signature == _meta_value(conn, TASKS_MIRROR_SIGNATURE_KEY, ""):
        return

    loaded = _parse_json_object(paths.tasks_file.read_text(encoding="utf-8"))
    if loaded is None:
        return
    tasks_raw = loaded.get("tasks")
    meta_raw = loaded.get("meta")
    mirror_tasks = [task for task in tasks_raw if isinstance(task, dict)] if isinstance(tasks_raw, list) else []
    db_tasks = _load_all_tasks(conn)
    merged_tasks = _merge_task_snapshots(db_tasks, mirror_tasks)
    next_value = _merged_next_task_number(
        db_tasks=db_tasks,
        mirror_tasks=mirror_tasks,
        db_value=next_task_number(conn),
        mirror_value=_coerce_positive_int(meta_raw.get("next_task_number", 1) if isinstance(meta_raw, dict) else 1),
    )

    conn.execute("DELETE FROM tasks")
    for task in merged_tasks:
        _upsert_task(conn, task)
    set_next_task_number(conn, next_value)
    _set_meta_value(conn, TASKS_MIRROR_SIGNATURE_KEY, signature)


def _reconcile_events_mirror(paths: TeamPaths, conn: sqlite3.Connection) -> None:
    if not paths.event_log.exists():
        return
    signature = _mirror_signature(paths.event_log)
    if not signature:
        return
    existing_count = _row_count(conn, "events")
    if existing_count > 0 and signature == _meta_value(conn, EVENTS_MIRROR_SIGNATURE_KEY, ""):
        return

    for raw in paths.event_log.read_text(encoding="utf-8").splitlines():
        parsed = _parse_json_object(raw)
        if parsed is None:
            continue
        _insert_event(conn, parsed)
    _set_meta_value(conn, EVENTS_MIRROR_SIGNATURE_KEY, signature)


def _merge_task_snapshots(db_tasks: list[dict[str, Any]], mirror_tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    db_map = {str(task.get("id") or "").strip(): task for task in db_tasks if str(task.get("id") or "").strip()}
    mirror_map = {str(task.get("id") or "").strip(): task for task in mirror_tasks if str(task.get("id") or "").strip()}
    merged: list[dict[str, Any]] = []
    for task_id in sorted(set(db_map) | set(mirror_map)):
        db_task = db_map.get(task_id)
        mirror_task = mirror_map.get(task_id)
        if db_task is None and mirror_task is not None:
            merged.append(mirror_task)
            continue
        if mirror_task is None and db_task is not None:
            merged.append(db_task)
            continue
        if db_task is None or mirror_task is None:
            continue
        merged.append(_prefer_task_snapshot(db_task, mirror_task))
    return merged


def _prefer_task_snapshot(db_task: dict[str, Any], mirror_task: dict[str, Any]) -> dict[str, Any]:
    db_timestamp = _task_timestamp(db_task)
    mirror_timestamp = _task_timestamp(mirror_task)
    if mirror_timestamp and (not db_timestamp or mirror_timestamp >= db_timestamp):
        return mirror_task
    return db_task


def _task_timestamp(task: dict[str, Any]) -> str:
    updated = str(task.get("updated_at") or "").strip()
    if updated:
        return updated
    return str(task.get("created_at") or "").strip()


def _merged_next_task_number(
    *,
    db_tasks: list[dict[str, Any]],
    mirror_tasks: list[dict[str, Any]],
    db_value: int,
    mirror_value: int,
) -> int:
    highest_seen = max(
        [_task_number(task.get("id")) for task in db_tasks + mirror_tasks],
        default=0,
    )
    return max(1, db_value, mirror_value, highest_seen + 1)


def _task_number(task_id: Any) -> int:
    raw = str(task_id or "").strip()
    if not raw.startswith("TASK-"):
        return 0
    try:
        return int(raw.split("-", 1)[1])
    except (IndexError, ValueError):
        return 0


def _coerce_positive_int(value: Any) -> int:
    try:
        coerced = int(value)
    except (TypeError, ValueError):
        return 1
    return max(1, coerced)
