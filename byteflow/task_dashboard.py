"""Read-only, bounded snapshots of the local autonomous task store."""
from contextlib import closing
from pathlib import Path
import sqlite3

from .task_agent import DEFAULT_DB

LIMIT = 100


def snapshot(path=None):
    path = Path(DEFAULT_DB if path is None else path)
    if not path.exists():
        return {"database": "not_initialized", "tasks": [], "counts": {}, "total": 0}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        columns = {row[1] for row in db.execute("PRAGMA table_info(tasks)")}
        kind = "kind" if "kind" in columns else "'browser' AS kind"
        rows = db.execute(
            f"SELECT id,goal,status,steps,budget,updated,readonly,{kind} "
            "FROM tasks ORDER BY updated DESC,id LIMIT ?", (LIMIT,)
        )
        tasks = [dict(row) for row in rows]
        for task in tasks:
            task["readonly"] = bool(task["readonly"])
        counts = dict(db.execute("SELECT status,COUNT(*) FROM tasks GROUP BY status"))
    return {"database": "ready", "tasks": tasks, "counts": counts, "total": sum(counts.values())}
