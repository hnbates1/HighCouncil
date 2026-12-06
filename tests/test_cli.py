"""The demo command runs offline and reads limits from the environment."""

from pathlib import Path

from highcouncil.cli import EXIT_LIMITED, main
from highcouncil.models import Phase
from highcouncil.store import DebateStore


def test_cli_fake_debate_prints_dissent(tmp_path: Path, capsys) -> None:
    db = tmp_path / "demo.db"
    code = main(
        [
            "debate",
            "Which civilization would prevail?",
            "--fake",
            "--db",
            str(db),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "no definitive conclusion" in captured.out
    assert "unresolved_disagreements" in captured.out
    assert "minority_positions" in captured.out
    assert "claims_by_participant" in captured.out
    debate_id = captured.out.split("debate_id=", 1)[1].splitlines()[0]
    loaded = DebateStore(f"sqlite:///{db}").load(debate_id)
    assert [rnd.phase for rnd in loaded.rounds] == [
        Phase.independent,
        Phase.critique,
        Phase.rebuttal,
    ]


def test_cli_without_fake_refuses_to_call_a_provider(capsys) -> None:
    code = main(["debate", "Question without a transport"])
    captured = capsys.readouterr()
    assert code == 1
    assert "no paid provider" in captured.err


def test_cli_turn_cap_exits_limited(tmp_path: Path, capsys) -> None:
    code = main(
        [
            "debate",
            "Turn cap",
            "--fake",
            "--max-turns",
            "1",
            "--db",
            str(tmp_path / "cap.db"),
        ]
    )
    captured = capsys.readouterr()
    assert EXIT_LIMITED == 2
    assert code == EXIT_LIMITED
    assert "status=aborted_limits" in captured.out


def test_cli_honors_max_rounds_from_the_environment(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("HIGHCOUNCIL_MAX_ROUNDS", "1")
    db = tmp_path / "short.db"
    code = main(["debate", "Short", "--fake", "--db", str(db)])
    captured = capsys.readouterr()
    assert code == 0
    debate_id = captured.out.split("debate_id=", 1)[1].splitlines()[0]
    loaded = DebateStore(f"sqlite:///{db}").load(debate_id)
    assert [rnd.phase for rnd in loaded.rounds] == [Phase.independent]
