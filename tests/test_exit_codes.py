"""The CI exit-code contract: 0 pass, 1 policy violation, 2 no verdict.

See "CI Exit Codes & Failure Modes" in the README. Input that is missing or
cannot be read has to be 2; it must never look like "nothing changed".
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from codeatlas_rs import cli


def run(*args) -> int:
    try:
        return cli.main([str(a) for a in args])
    except SystemExit as exc:
        assert isinstance(exc.code, int), "a string code exits 1, which means a violation"
        return exc.code


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "a.py").write_text("def a():\n    return 1\n")
    return root


@pytest.fixture
def maps(repo, tmp_path):
    """(unchanged, changed) analysis pairs."""
    assert run("full", "--local", repo, "--output-dir", tmp_path / "one") == 0
    (repo / "a.py").write_text("def b():\n    return 1\n")
    assert run("full", "--local", repo, "--output-dir", tmp_path / "two") == 0
    return tmp_path / "one" / "analysis.json", tmp_path / "two" / "analysis.json"


def test_diff_pass_and_violation(maps):
    one, two = maps
    assert run("diff", one, one, "--fail-on-change") == 0
    assert run("diff", one, two) == 0  # no gate was asked for
    assert run("diff", one, two, "--fail-on-change") == 1
    assert run("diff", one, two, "--format", "paif", "--fail-on", "low") == 1
    assert run("diff", one, two, "--format", "paif", "--fail-on", "critical") == 0


def test_gate_flag_that_would_be_ignored_is_2(maps, capsys):
    """Used to exit 0 whatever changed."""
    assert run("diff", *maps, "--fail-on", "low") == 2
    assert "--format paif" in capsys.readouterr().err
    assert run("diff", *maps, "--output", "x.json") == 2


@pytest.mark.parametrize("text", [None, "{oops", "[]", '{"methods_index": {}, "components": [1]}'])
def test_unreadable_analysis_is_2(maps, tmp_path, text):
    bad = tmp_path / "bad.json"
    if text is not None:
        bad.write_text(text)
    for pair in ((bad, maps[0]), (maps[0], bad)):
        assert run("diff", *pair, "--fail-on-change") == 2


def test_full_with_nothing_to_analyze_is_2(tmp_path):
    assert run("full", "--local", tmp_path / "missing") == 2
    (tmp_path / "empty").mkdir()
    assert run("full", "--local", tmp_path / "empty") == 2


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs permissions")
def test_unreadable_source_is_2(repo):
    secret = repo / "secret.py"
    secret.write_text("def s():\n    pass\n")
    secret.chmod(0)
    try:
        assert run("full", "--local", repo) == 2
    finally:
        secret.chmod(0o644)


@pytest.mark.parametrize("extra", [[], ["--cache"]])
def test_syntax_error_is_reported_and_strict_makes_it_2(repo, capsys, extra):
    (repo / "broken.py").write_text("def broken(:\n    return\n")
    for _ in range(2):  # the second --cache run is a cache hit
        assert run("full", "--local", repo, *extra) == 0
        assert "broken.py (syntax error)" in capsys.readouterr().err
    assert run("full", "--local", repo, "--strict", *extra) == 2


def test_clean_source_does_not_warn(repo, capsys):
    (repo / "README.md").write_text("not source\n")
    assert run("full", "--local", repo, "--strict") == 0
    assert "warning" not in capsys.readouterr().err


def test_cache_hit_still_writes_the_paif_document(repo, tmp_path):
    out = tmp_path / "out"
    assert run("full", "--local", repo, "--output-dir", out, "--cache") == 0
    assert run("full", "--local", repo, "--output-dir", out, "--cache", "--paif") == 0
    assert json.loads((out / "codeatlas.paif.json").read_text())["tool"]["name"] == "CodeAtlas"


@pytest.mark.parametrize("kind", ["auth", "quota"])
def test_llm_refusal_is_2(repo, monkeypatch, kind):
    from codeatlas_rs import llm

    def refuse(analysis):
        raise llm.LLMError("no", kind=kind)

    monkeypatch.setattr(llm, "resolve_config", lambda: object())
    monkeypatch.setattr(llm, "enrich", refuse)
    assert run("full", "--local", repo) == 2


def test_query_and_render(repo, tmp_path):
    assert run("full", "--local", repo) == 0
    assert run("query", repo, "a") == 0
    assert run("query", repo, "nope") == 2
    assert run("query", repo, "nope", "--format", "json") == 2
    assert run("query", tmp_path, "a") == 2
    assert run("render", tmp_path / "missing.json") == 2


@pytest.mark.parametrize("args", [[], ["nope"], ["diff"], ["diff", "a", "b", "--nope"]])
def test_usage_errors_are_2(args):
    assert run(*args) == 2


class _Panic(BaseException):
    """Like pyo3's PanicException, which is not an Exception."""


@pytest.mark.parametrize("error,expected", [(RuntimeError(), 2), (_Panic(), 2), (KeyboardInterrupt(), 130)])
def test_crash_is_2_and_interrupt_is_130(monkeypatch, repo, error, expected):
    def boom(args):
        raise error

    monkeypatch.setattr(cli, "run_full", boom)
    assert run("full", "--local", repo) == expected


def test_codes_reach_the_shell(maps, tmp_path):
    def shell(*args):
        command = [sys.executable, "-m", "codeatlas_rs.cli", *map(str, args)]
        return subprocess.run(command, capture_output=True, timeout=60).returncode

    assert shell("diff", *maps, "--fail-on-change") == 1
    assert shell("family", "--inbox", tmp_path / "missing") == 2


@pytest.mark.skipif(os.name == "nt", reason="POSIX pipes")
def test_closed_pipe_is_not_a_pass(maps):
    read_end, write_end = os.pipe()
    os.close(read_end)
    try:
        command = [sys.executable, "-m", "codeatlas_rs.cli", "diff", *map(str, maps)]
        done = subprocess.run(command, stdout=write_end, stderr=subprocess.PIPE, timeout=60)
    finally:
        os.close(write_end)
    assert done.returncode == 2, done.stderr
