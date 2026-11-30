"""Where the app reads its inputs from: the main checkout's `data/`, the same folder from every worktree of it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_coc import constants
from ai_coc.adapters.config import ConfigStore

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _run_from(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(constants, "__file__", str(root / "src" / "ai_coc" / "constants.py"))


def test_a_main_checkout_keeps_its_inputs_in_its_own_data_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    _run_from(tmp_path / "repo", monkeypatch)
    assert constants.input_root() == (tmp_path / "repo" / "data").resolve()
    assert (tmp_path / "repo" / "data").is_dir()


def test_a_linked_worktree_reads_the_main_checkouts_data_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gitdir = tmp_path / "main" / ".git" / "worktrees" / "wt"
    gitdir.mkdir(parents=True)
    (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
    (tmp_path / "wt").mkdir()
    (tmp_path / "wt" / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
    _run_from(tmp_path / "wt", monkeypatch)
    assert constants.input_root() == (tmp_path / "main" / "data").resolve()
    assert not (tmp_path / "wt" / "data").exists()


def test_a_package_outside_any_checkout_keeps_them_in_the_runtime_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run_from(tmp_path / "site", monkeypatch)
    monkeypatch.setattr(constants, "data_root", lambda: tmp_path / "home")
    assert constants.input_root() == tmp_path / "home"


def test_the_settings_file_is_read_from_the_inputs_folder(tmp_path: Path) -> None:
    assert ConfigStore().path == tmp_path / "config.json"
