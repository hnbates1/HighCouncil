"""The secret scanner flags a fixture and accepts this repository."""

from pathlib import Path

from scripts.scan_secrets import main, scan_paths


def test_scanner_flags_a_private_key(tmp_path: Path) -> None:
    target = tmp_path / "leak.txt"
    marker = "-----BEGIN " + "PRIVATE KEY-----"
    target.write_text(f"value = '{marker}'\n", encoding="utf-8")
    findings = scan_paths([target])
    assert findings
    assert "private-key" in findings[0]
    assert marker not in findings[0]


def test_scanner_flags_an_assigned_token(tmp_path: Path) -> None:
    target = tmp_path / "config.py"
    name = "api" + "_key"
    target.write_text(f"{name} = 'supersecretvalue'\n", encoding="utf-8")
    findings = scan_paths([target])
    assert any("assigned-secret" in finding for finding in findings)


def test_repository_scan_is_clean() -> None:
    assert main() == 0
