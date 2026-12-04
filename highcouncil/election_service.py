"""Trusted coordinator election service; credentials never enter the audit log."""

import hmac
import json
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import asdict

from highcouncil.election import Election, Status
from highcouncil.sqliteutil import prepare_sqlite_file


def _secret(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("missing credentials")
    return value


def _token_ok(expected: object, presented: object) -> bool:
    """Constant-time match. Non-strings and errors fail closed."""

    if (
        not isinstance(expected, str)
        or not isinstance(presented, str)
        or not expected
        or not presented
    ):
        return False
    try:
        return hmac.compare_digest(expected, presented)
    except (TypeError, ValueError):
        return False


def _exact_int(value: object) -> bool:
    """Reject bool. ``True == 1`` would otherwise satisfy a generation check."""

    return isinstance(value, int) and not isinstance(value, bool)


class ElectionService:
    def __init__(self, path, credentials, owner_token, *, clock=time.time):
        owner_token = _secret(owner_token)
        if not isinstance(credentials, dict) or not credentials:
            raise ValueError("missing credentials")
        clean: dict[str, str] = {}
        for key, value in credentials.items():
            if not isinstance(key, str) or not key:
                raise ValueError("missing credentials")
            clean[key] = _secret(value)
        if len(set(clean.values()) | {owner_token}) != len(clean) + 1:
            raise ValueError("credentials must be distinct")
        self.path = str(path)
        self.credentials = clean
        self.owner_token = owner_token
        self.clock = clock
        prepare_sqlite_file(self.path)
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS election_events (
                topic TEXT NOT NULL, generation INTEGER NOT NULL,
                seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
                payload TEXT NOT NULL, ts REAL NOT NULL)""")

    @contextmanager
    def _transaction(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _owner(self, token):
        if not _token_ok(self.owner_token, token):
            raise PermissionError("owner authentication failed")

    def _append(self, db, topic, generation, kind, payload):
        db.execute(
            "INSERT INTO election_events(topic,generation,kind,payload,ts) VALUES(?,?,?,?,?)",
            (topic, generation, kind, json.dumps(payload), self.clock()),
        )

    def _load(self, db, topic):
        rows = db.execute(
            "SELECT generation,kind,payload FROM election_events WHERE topic=? ORDER BY seq",
            (topic,),
        ).fetchall()
        if not rows:
            raise KeyError(topic)
        generation = rows[-1][0]
        election = None
        deadline = 0
        duration = 0
        for gen, kind, raw in rows:
            if gen != generation:
                continue
            p = json.loads(raw)
            if kind == "start":
                election = Election(topic, set(p["voters"]), set(p["nominees"]))
                deadline, duration = p["deadline"], p["duration"]
            elif kind == "vote":
                election.vote(p["voter"], p["candidate"], p["rationale"])
            elif kind == "close":
                election.close_round()
                deadline = p["deadline"]
            elif kind == "owner":
                election.resolve_by_owner(p["candidate"])
        return generation, election, deadline, duration

    def start(self, topic, voters, nominees, token, *, duration=300, replace=False):
        self._owner(token)
        if (
            isinstance(duration, bool)
            or not isinstance(duration, (int, float))
            or not 1 <= duration <= 86400
            or not isinstance(voters, (set, list, tuple))
            or not set(voters) <= self.credentials.keys()
        ):
            raise ValueError("invalid duration or voter credentials")
        Election(topic, set(voters), set(nominees))
        with self._transaction() as db:
            try:
                generation, _previous, _, _ = self._load(db, topic)
            except KeyError:
                generation = 0
            else:
                if not replace:
                    raise ValueError("election already exists")
            self._append(
                db,
                topic,
                generation + 1,
                "start",
                {
                    "voters": sorted(voters),
                    "nominees": sorted(nominees),
                    "duration": duration,
                    "deadline": self.clock() + duration,
                },
            )

    def vote(self, topic, voter, candidate, rationale, token, *, generation, round_number):
        expected = self.credentials.get(voter) if isinstance(voter, str) else None
        if not _token_ok(expected, token):
            raise PermissionError("voter authentication failed")
        if not _exact_int(generation) or not _exact_int(round_number):
            raise ValueError("stale ballot")
        if not isinstance(candidate, str) or not isinstance(rationale, str):
            raise ValueError("invalid ballot")
        with self._transaction() as db:
            gen, election, deadline, _ = self._load(db, topic)
            current_round = 2 if election.result.status == Status.RUNOFF else 1
            if gen != generation or current_round != round_number:
                raise ValueError("stale ballot")
            if self.clock() >= deadline:
                raise ValueError("deadline expired")
            election.vote(voter, candidate, rationale)
            self._append(
                db,
                topic,
                gen,
                "vote",
                {
                    "voter": voter,
                    "candidate": candidate,
                    "rationale": rationale,
                },
            )

    def close(self, topic, token):
        self._owner(token)
        with self._transaction() as db:
            gen, election, deadline, duration = self._load(db, topic)
            if self.clock() < deadline:
                raise ValueError("round still open")
            result = election.close_round()
            self._append(db, topic, gen, "close", {"deadline": self.clock() + duration})
            return result

    def resolve(self, topic, candidate, token):
        self._owner(token)
        with self._transaction() as db:
            gen, election, _, _ = self._load(db, topic)
            result = election.resolve_by_owner(candidate)
            self._append(db, topic, gen, "owner", {"candidate": candidate})
            return result

    def status(self, topic):
        with self._transaction() as db:
            gen, election, deadline, _ = self._load(db, topic)
            return {"generation": gen, "deadline": deadline, **asdict(election.result)}

    def audit(self, topic, token):
        self._owner(token)
        with self._transaction() as db:
            return db.execute(
                "SELECT generation,kind,payload,ts FROM election_events WHERE topic=? ORDER BY seq",
                (topic,),
            ).fetchall()
