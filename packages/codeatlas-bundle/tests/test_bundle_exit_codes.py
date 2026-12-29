"""`codeatlas-bundle` exit codes: 0 current, 1 stale, 2 no verdict."""

from __future__ import annotations

import pytest

from codeatlas_bundle import cli
from codeatlas_bundle.cli import main


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "a.py").write_text("def a():\n    return 1\n")
    assert main(["init", "--repo", str(tmp_path)]) == 0
    assert main(["build", "--repo", str(tmp_path)]) == 0
    return tmp_path


def test_current_and_stale(repo):
    assert main(["check", "--repo", str(repo)]) == 0
    (repo / "b.py").write_text("def b():\n    return 1\n")
    assert main(["check", "--repo", str(repo)]) == 1


@pytest.mark.parametrize("text", ["{oops", "[]", '{"formats": ["pdf"]}'])
def test_bad_config_is_2(repo, text):
    (repo / "codeatlas.json").write_text(text)
    assert main(["check", "--repo", str(repo)]) == 2
    assert main(["build", "--repo", str(repo)]) == 2


def test_missing_repo_and_existing_config_are_2(repo):
    assert main(["check", "--repo", str(repo / "missing")]) == 2
    assert main(["init", "--repo", str(repo)]) == 2


def test_interrupt_is_130(repo, monkeypatch):
    def boom(args):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_cmd_check", boom)
    assert main(["check", "--repo", str(repo)]) == 130
