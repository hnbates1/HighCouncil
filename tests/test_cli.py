"""The demo command runs offline and reads limits from the environment."""

from pathlib import Path

from highcouncil.cli import main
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


def test_manual_roster_is_explicit_and_restored(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("HIGHCOUNCIL_TRANSPORT_TOKEN", "test-token")
    db = tmp_path / "debate.db"
    queue = tmp_path / "queue.db"
    code = main(
        [
            "debate",
            "Who should speak?",
            "--manual",
            "--participants",
            "gemini",
            "claude",
            "--db",
            str(db),
            "--queue-db",
            str(queue),
            "--max-rounds",
            "1",
        ]
    )
    captured = capsys.readouterr()
    assert code == 3
    assert "agent=gemini" in captured.out
    assert "agent=claude" in captured.out
    assert "agent=chatgpt" not in captured.out
    debate_id = captured.out.split("debate_id=", 1)[1].splitlines()[0]
    loaded = DebateStore(f"sqlite:///{db}").load(debate_id)
    assert {item.id for item in loaded.participants} == {"gemini", "claude"}

    resumed = main(
        [
            "debate",
            "--manual",
            "--resume",
            debate_id,
            "--db",
            str(db),
            "--queue-db",
            str(queue),
        ]
    )
    resumed_out = capsys.readouterr().out
    assert resumed == 3
    assert "agent=gemini" in resumed_out
    assert "agent=claude" in resumed_out
    assert "agent=chatgpt" not in resumed_out


def test_manual_roster_rejects_invalid_or_misplaced_ids(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("HIGHCOUNCIL_TRANSPORT_TOKEN", "test-token")
    db = tmp_path / "debate.db"
    queue = tmp_path / "queue.db"
    base = ["debate", "Question", "--manual", "--db", str(db), "--queue-db", str(queue)]
    for extra in (
        ["--participants", "Gemini", "claude"],
        ["--participants", "gemini"],
        ["--participants", "gemini", "gemini"],
        ["--participants", "../etc", "claude"],
        ["--participants", "gemini claude"],
    ):
        code = main([*base, *extra])
        captured = capsys.readouterr()
        assert code == 1
        assert captured.out == ""
    assert main(["debate", "Question", "--fake", "--participants", "gemini", "claude"]) == 1
    capsys.readouterr()
    resume_with_roster = main(
        ["debate", "--manual", "--resume", "abc", "--participants", "gemini", "claude"]
    )
    assert resume_with_roster == 1


def test_cli_honors_max_rounds_from_the_environment(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("HIGHCOUNCIL_MAX_ROUNDS", "1")
    db = tmp_path / "short.db"
    code = main(["debate", "Short", "--fake", "--db", str(db)])
    captured = capsys.readouterr()
    assert code == 0
    debate_id = captured.out.split("debate_id=", 1)[1].splitlines()[0]
    loaded = DebateStore(f"sqlite:///{db}").load(debate_id)
    assert [rnd.phase for rnd in loaded.rounds] == [Phase.independent]
