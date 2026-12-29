"""History-specific tests use the same directory inventory and restart implementation."""
from pathlib import Path

import pytest

from tools import forex_history as history


def test_history_cycle_and_checkpoint(tmp_path, monkeypatch):
    j = history.journal
    root = tmp_path / "FOREX"
    rows = []
    for rank, old in enumerate(("F2", "F1"), 1):
        source = root / "2018" / old
        source.mkdir(parents=True)
        (source / "notes.txt").write_bytes(old.encode())
        target = source.with_name(f"F{rank}")
        rows.append(dict(identity="saved-" + old, old=old, new=target.name, account="Demo",
                         symbol="AUDUSD", source=str(source), target=str(target), claims=[],
                         link=old, new_link=target.name))
    monkeypatch.setattr(history, "history_map", lambda *_: dict(
        trades=rows, errors=[], unmatched_claims=[], sha256="revision"))
    _, plan = history.history_plan(None, root, {})
    for prefix in range(len(plan["moves"]) + 1):
        for move in plan["moves"][:prefix]:
            Path(move["source"]).rename(move["target"])
        j._move_forex_folders(plan, forward=False)
        for row in rows:
            assert (Path(row["source"]) / "notes.txt").read_bytes() == row["old"].encode()
    preview, _ = history.history_plan(None, root, {})
    changed, _ = history.history_plan(None, root, {"other": {}})
    assert preview["mapping_hash"] != changed["mapping_hash"]
    (root / "2018" / "F2" / "notes.txt").write_bytes(b"revision")
    assert history.history_plan(None, root, {})[0]["mapping_hash"] != preview["mapping_hash"]
    (root / "2018" / "F2" / "notes.txt").write_bytes(b"F2")
    _, plan = history.history_plan(None, root, {})
    j._move_forex_folders(plan, forward=True)
    j._move_forex_folders(plan, forward=True)
    for row in rows:
        assert (Path(row["target"]) / "notes.txt").read_bytes() == row["old"].encode()
    j._move_forex_folders(plan, forward=False)
    (root / "2018" / "F2" / "notes.txt").write_bytes(b"user save")
    with pytest.raises(ValueError):
        j._move_forex_folders(plan, forward=True)
    assert (root / "2018" / "F1" / "notes.txt").read_bytes() == b"F1"


def test_history_exact_package_preflight(tmp_path, monkeypatch):
    import hashlib

    source = tmp_path / "source.xlsx"
    candidate = tmp_path / "review.xlsx"
    source.write_bytes(b"revision")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="hash"):
        history.reviewed_plan(source, "digest-only")
    with pytest.raises(ValueError, match="changed"):
        history.stage_verified_source(source, candidate, "obsolete", {})
    monkeypatch.setattr(history.journal, "verify_saved_journal_workbook",
                        lambda *a, **k: dict(ok=False, cell="AR4"))
    with pytest.raises(ValueError, match="AR4"):
        history.stage_verified_source(source, candidate, digest, {})
    assert not candidate.exists()
    monkeypatch.setattr(history.journal, "verify_saved_journal_workbook",
                        lambda *a, **k: dict(ok=True))
    history.stage_verified_source(source, candidate, digest, {})
    assert candidate.read_bytes() == source.read_bytes()
    with pytest.raises(FileExistsError):
        history.stage_verified_source(source, candidate, digest, {})
