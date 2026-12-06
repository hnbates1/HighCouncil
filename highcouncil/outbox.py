"""Private durable outbox. A claimed external send is never automatically repeated."""

import hashlib
import json
import sqlite3
import time
from pathlib import Path

from highcouncil.models import TurnRequest, TurnResult
from highcouncil.sqliteutil import prepare_sqlite_file, tighten_sqlite_file


class Outbox:
    def __init__(self, path: str):
        prepare_sqlite_file(path)
        self.db = sqlite3.connect(path, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, request TEXT NOT NULL, "
            "stage TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL, "
            "cost REAL NOT NULL, metadata TEXT NOT NULL DEFAULT '{}', result TEXT)"
        )
        self.db.commit()
        if path != ":memory:":
            tighten_sqlite_file(Path(path))

    def enqueue(self, request: TurnRequest, cost: float, ttl: float) -> str:
        # Stable even if the coordinator crashes before saving its pending turn.
        task_id = hashlib.sha256(
            f"{request.debate_id}:{request.participant_id}:{request.phase.value}".encode()
        ).hexdigest()
        if self._same_task(task_id, request, cost):
            return task_id
        now = time.time()
        try:
            with self.db:
                self.db.execute(
                    "INSERT INTO tasks(id,request,stage,created,expires,cost) VALUES(?,?,?,?,?,?)",
                    (task_id, request.model_dump_json(), "ready", now, now + ttl, cost),
                )
        except sqlite3.IntegrityError:
            if self._same_task(task_id, request, cost):
                return task_id
            raise
        return task_id

    def _same_task(self, task_id: str, request: TurnRequest, cost: float) -> bool:
        existing = self.get(task_id)
        if existing is None:
            return False
        original = TurnRequest.model_validate_json(existing["request"])
        if (
            original.prompt != request.prompt
            or existing["cost"] != cost
            or original.model_options != request.model_options
            or original.model_selector != request.model_selector
            or original.budget_allowance != request.budget_allowance
        ):
            raise ValueError("outbox task configuration changed")
        return True

    def get(self, task_id: str):
        return self.db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()

    def claim(self, task_id: str) -> bool:
        with self.db:
            return (
                self.db.execute(
                    "UPDATE tasks SET stage='sending' WHERE id=? AND stage='ready'", (task_id,)
                ).rowcount
                == 1
            )

    def wait(self, task_id: str, metadata: dict) -> None:
        with self.db:
            changed = self.db.execute(
                "UPDATE tasks SET stage='waiting', metadata=? WHERE id=? AND stage='sending'",
                (json.dumps(metadata), task_id),
            ).rowcount
        if changed != 1:
            raise RuntimeError("outbox task left the sending state")

    def finish(self, task_id: str, result: TurnResult) -> TurnResult:
        with self.db:
            self.db.execute(
                "UPDATE tasks SET stage='done',result=? WHERE id=? AND stage!='done'",
                (result.model_dump_json(), task_id),
            )
        return TurnResult.model_validate_json(self.get(task_id)["result"])

    def close(self):
        self.db.close()
