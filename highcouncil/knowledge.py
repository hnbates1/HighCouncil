"""Replaceable knowledge sink.

Senselab can be one implementation later. The coordinator publishes a summary
here after a debate reaches a terminal state. Failure to publish does not
roll back the SQLite record.
"""

from typing import Protocol

from highcouncil.models import PublishedDebate


class KnowledgeSink(Protocol):
    def publish(self, record: PublishedDebate) -> None:
        """Accept a debate summary. Implementations must not be required to run."""


class NullKnowledgeSink:
    """Default sink. Discards the summary. The debate stays in SQLite."""

    def publish(self, record: PublishedDebate) -> None:
        return None
