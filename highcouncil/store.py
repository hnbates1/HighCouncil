"""SQLite persistence. This database is the source of truth for a debate."""

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import DateTime, Float, ForeignKey, String, Text, create_engine, event, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from highcouncil.models import (
    Debate,
    DebateLimits,
    DebateStatus,
    Participant,
    Phase,
    Question,
    Round,
    Synthesis,
    Turn,
    TurnStatus,
)
from highcouncil.sqliteutil import (
    normalize_sqlite_url,
    prepare_sqlite_file,
    sqlite_path_from_url,
    tighten_sqlite_file,
)


class Base(DeclarativeBase):
    pass


def _ensure_turn_attribution(engine) -> None:
    """Add the attribution column when an older debate file is opened."""

    with engine.begin() as conn:
        rows = conn.exec_driver_sql("PRAGMA table_info(turns)").fetchall()
        if not rows:
            return
        names = {row[1] for row in rows}
        if "attribution" not in names:
            conn.exec_driver_sql("ALTER TABLE turns ADD COLUMN attribution TEXT")


def _now() -> datetime:
    return datetime.now(UTC)


class DebateRow(Base):
    __tablename__ = "debates"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    question_id: Mapped[str] = mapped_column(String(36))
    question_text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32))
    limits_json: Mapped[str] = mapped_column(Text)
    spent_units: Mapped[float] = mapped_column(Float, default=0.0)
    reserved_units: Mapped[float] = mapped_column(Float, default=0.0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ParticipantRow(Base):
    __tablename__ = "participants"

    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    debate_id: Mapped[str] = mapped_column(ForeignKey("debates.id"), primary_key=True)
    label: Mapped[str] = mapped_column(String(80))
    adapter_key: Mapped[str] = mapped_column(String(80))


class RoundRow(Base):
    __tablename__ = "rounds"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    debate_id: Mapped[str] = mapped_column(ForeignKey("debates.id"))
    index: Mapped[int]
    phase: Mapped[str] = mapped_column(String(32))


class TurnRow(Base):
    __tablename__ = "turns"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    debate_id: Mapped[str] = mapped_column(ForeignKey("debates.id"))
    round_id: Mapped[str] = mapped_column(ForeignKey("rounds.id"))
    participant_id: Mapped[str] = mapped_column(String(80))
    phase: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32))
    prompt: Mapped[str] = mapped_column(Text, default="")
    raw_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    cost_units: Mapped[float] = mapped_column(Float, default=0.0)
    reserved_units: Mapped[float] = mapped_column(Float, default=0.0)
    request_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attribution: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SynthesisRow(Base):
    __tablename__ = "syntheses"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    debate_id: Mapped[str] = mapped_column(ForeignKey("debates.id"), unique=True)
    content_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AuditRow(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    debate_id: Mapped[str] = mapped_column(String(36))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(80))
    detail: Mapped[str] = mapped_column(Text, default="")


class DebateStore:
    def __init__(self, url: str) -> None:
        # SQLite does its own file locking. busy_timeout waits on every OS;
        # there is no fcntl or msvcrt lock in this process.
        url = normalize_sqlite_url(url)
        db_path = sqlite_path_from_url(url)
        if db_path is not None:
            prepare_sqlite_file(db_path)
        self.engine = create_engine(
            url,
            future=True,
            connect_args={"check_same_thread": False, "timeout": 5.0},
        )

        @event.listens_for(self.engine, "connect")
        def _enable_foreign_keys(dbapi_conn, _connection_record) -> None:  # type: ignore[no-untyped-def]
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()

        Base.metadata.create_all(self.engine)
        _ensure_turn_attribution(self.engine)
        if db_path is not None:
            tighten_sqlite_file(Path(db_path))
        self._session = sessionmaker(bind=self.engine, expire_on_commit=False, future=True)

    def create_debate(
        self,
        question: str,
        participants: list[Participant],
        limits: DebateLimits,
    ) -> str:
        debate_id = uuid4().hex
        now = _now()
        with self._session() as session:
            session.add(
                DebateRow(
                    id=debate_id,
                    question_id=uuid4().hex,
                    question_text=question,
                    status=DebateStatus.running.value,
                    limits_json=limits.model_dump_json(),
                    spent_units=0.0,
                    reserved_units=0.0,
                    error=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            for participant in participants:
                session.add(
                    ParticipantRow(
                        id=participant.id,
                        debate_id=debate_id,
                        label=participant.label,
                        adapter_key=participant.adapter_key,
                    )
                )
            session.add(
                AuditRow(
                    debate_id=debate_id,
                    ts=now,
                    actor="coordinator",
                    action="debate_created",
                    detail=question[:500],
                )
            )
            session.commit()
        return debate_id

    def set_status(self, debate_id: str, status: DebateStatus, error: str | None = None) -> None:
        with self._session() as session:
            row = self._debate(session, debate_id)
            row.status = status.value
            row.error = error
            row.updated_at = _now()
            session.commit()

    def audit(self, debate_id: str, action: str, detail: str, actor: str = "coordinator") -> None:
        with self._session() as session:
            session.add(
                AuditRow(
                    debate_id=debate_id,
                    ts=_now(),
                    actor=actor,
                    action=action,
                    detail=detail[:2000],
                )
            )
            session.commit()

    def ensure_round(self, debate_id: str, index: int, phase: Phase) -> str:
        with self._session() as session:
            existing = session.scalar(
                select(RoundRow).where(RoundRow.debate_id == debate_id, RoundRow.index == index)
            )
            if existing is not None:
                return existing.id
            round_id = uuid4().hex
            session.add(RoundRow(id=round_id, debate_id=debate_id, index=index, phase=phase.value))
            session.commit()
            return round_id

    def budget_state(self, debate_id: str) -> tuple[float, float]:
        with self._session() as session:
            row = self._debate(session, debate_id)
            return row.spent_units, row.reserved_units

    def count_invocations(self, debate_id: str) -> int:
        with self._session() as session:
            rows = session.scalars(select(TurnRow).where(TurnRow.debate_id == debate_id)).all()
            return sum(1 for row in rows if row.status != TurnStatus.skipped.value)

    def has_pending(self, debate_id: str) -> bool:
        with self._session() as session:
            rows = session.scalars(
                select(TurnRow).where(
                    TurnRow.debate_id == debate_id,
                    TurnRow.status == TurnStatus.pending.value,
                )
            ).all()
            return bool(rows)

    def insert_turn(
        self,
        *,
        debate_id: str,
        round_id: str,
        participant_id: str,
        phase: Phase,
        status: TurnStatus,
        prompt: str,
        reserved_units: float = 0.0,
        request_id: str | None = None,
        raw_text: str | None = None,
        content: dict | None = None,
        cost_units: float = 0.0,
        error: str | None = None,
        turn_id: str | None = None,
        attribution: str | None = None,
    ) -> str:
        turn_id = turn_id or uuid4().hex
        now = _now()
        with self._session() as session:
            session.add(
                TurnRow(
                    id=turn_id,
                    debate_id=debate_id,
                    round_id=round_id,
                    participant_id=participant_id,
                    phase=phase.value,
                    status=status.value,
                    prompt=prompt,
                    raw_text=raw_text,
                    content_json=json.dumps(content) if content is not None else None,
                    cost_units=cost_units,
                    reserved_units=reserved_units,
                    request_id=request_id,
                    error=error,
                    attribution=attribution,
                    created_at=now,
                )
            )
            debate = self._debate(session, debate_id)
            if reserved_units:
                debate.reserved_units += reserved_units
            if status in {TurnStatus.complete, TurnStatus.failed} and cost_units:
                debate.spent_units += cost_units
            debate.updated_at = now
            session.commit()
        return turn_id

    def settle_turn(
        self,
        debate_id: str,
        turn_id: str,
        *,
        status: TurnStatus,
        raw_text: str | None,
        content: dict | None,
        actual_cost: float,
        error: str | None = None,
        attribution: str | None = None,
    ) -> None:
        """Release this turn's reservation and record the actual cost once."""

        with self._session() as session:
            turn = session.get(TurnRow, turn_id)
            if turn is None:
                raise KeyError(turn_id)
            if turn.status != TurnStatus.pending.value:
                raise RuntimeError(f"turn {turn_id} is {turn.status}, not pending")
            debate = self._debate(session, debate_id)
            debate.reserved_units = max(0.0, debate.reserved_units - turn.reserved_units)
            if status in {TurnStatus.complete, TurnStatus.failed}:
                debate.spent_units += actual_cost
            turn.reserved_units = 0.0
            turn.cost_units = actual_cost
            turn.status = status.value
            turn.raw_text = raw_text
            turn.content_json = json.dumps(content) if content is not None else None
            turn.error = error
            turn.attribution = attribution
            debate.updated_at = _now()
            session.commit()

    def save_synthesis(self, debate_id: str, synthesis: Synthesis) -> None:
        payload = synthesis.model_dump_json()
        with self._session() as session:
            existing = session.scalar(
                select(SynthesisRow).where(SynthesisRow.debate_id == debate_id)
            )
            if existing is None:
                session.add(
                    SynthesisRow(
                        id=uuid4().hex,
                        debate_id=debate_id,
                        content_json=payload,
                        created_at=_now(),
                    )
                )
            else:
                existing.content_json = payload
            session.commit()

    def load(self, debate_id: str) -> Debate:
        with self._session() as session:
            row = self._debate(session, debate_id)
            participants = session.scalars(
                select(ParticipantRow)
                .where(ParticipantRow.debate_id == debate_id)
                .order_by(ParticipantRow.label, ParticipantRow.id)
            ).all()
            rounds = session.scalars(
                select(RoundRow).where(RoundRow.debate_id == debate_id).order_by(RoundRow.index)
            ).all()
            turns = session.scalars(select(TurnRow).where(TurnRow.debate_id == debate_id)).all()
            synthesis_row = session.scalar(
                select(SynthesisRow).where(SynthesisRow.debate_id == debate_id)
            )
            index_by_round = {item.id: item.index for item in rounds}
            by_round: dict[str, list[Turn]] = {}
            for turn in turns:
                by_round.setdefault(turn.round_id, []).append(
                    self._turn(turn, index_by_round.get(turn.round_id, 0))
                )
            return Debate(
                id=row.id,
                question=Question(id=row.question_id, text=row.question_text),
                participants=[
                    Participant(id=item.id, label=item.label, adapter_key=item.adapter_key)
                    for item in participants
                ],
                status=DebateStatus(row.status),
                limits=DebateLimits.model_validate_json(row.limits_json),
                rounds=[
                    Round(
                        id=item.id,
                        debate_id=item.debate_id,
                        index=item.index,
                        phase=Phase(item.phase),
                        turns=sorted(
                            by_round.get(item.id, []),
                            key=lambda turn: turn.participant_id,
                        ),
                    )
                    for item in rounds
                ],
                synthesis=(
                    Synthesis.model_validate_json(synthesis_row.content_json)
                    if synthesis_row is not None
                    else None
                ),
                spent_units=row.spent_units,
                reserved_units=row.reserved_units,
                error=row.error,
                created_at=row.created_at,
            )

    def _debate(self, session: Session, debate_id: str) -> DebateRow:
        row = session.get(DebateRow, debate_id)
        if row is None:
            raise KeyError(debate_id)
        return row

    def _turn(self, row: TurnRow, round_index: int) -> Turn:
        content = json.loads(row.content_json) if row.content_json else None
        return Turn(
            id=row.id,
            debate_id=row.debate_id,
            round_index=round_index,
            phase=Phase(row.phase),
            participant_id=row.participant_id,
            status=TurnStatus(row.status),
            prompt=row.prompt,
            raw_text=row.raw_text,
            content=content,
            cost_units=row.cost_units,
            reserved_units=row.reserved_units,
            request_id=row.request_id,
            error=row.error,
            attribution=row.attribution,
        )
