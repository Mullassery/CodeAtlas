"""PAIF output: architecture changes as findings, schema-valid, family exit codes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from codeatlas_rs.cli import main

SCHEMA = json.loads((Path(__file__).parent / "paif-1.0.schema.json").read_text())


def _validate(doc: dict) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(doc, SCHEMA)


def _analyse(repo: Path, out: Path, *extra: str) -> Path:
    main(["full", "--local", str(repo), "--output-dir", str(out), *extra])
    return out / "analysis.json"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "lib").mkdir(parents=True)
    (root / "dags").mkdir()
    (root / "lib" / "util.py").write_text("def load(x):\n    return x\n\n\ndef clean(x):\n    return x.strip()\n")
    (root / "dags" / "job.py").write_text("from lib.util import load\n\n\ndef run():\n    return load(1)\n")
    return root


def test_diff_reports_every_change_with_file_links(repo, tmp_path, capsys):
    before = _analyse(repo, tmp_path / "a")
    # same line range for load(), different body; clean() removed
    (repo / "lib" / "util.py").write_text("def load(x):\n    return x * 2\n")
    after = _analyse(repo, tmp_path / "b")
    capsys.readouterr()

    main(["diff", str(before), str(after), "--format", "paif"])
    doc = json.loads(capsys.readouterr().out)
    _validate(doc)
    found = {(f["rule_id"], f["resource"]["id"]): f for f in doc["findings"]}
    removed = found[("ATLAS.SYMBOL.REMOVED", "code.symbol:lib.util.clean")]
    assert removed["severity"] == "low"
    assert removed["related_resources"] == [{"id": "file:lib/util.py", "relation": "part_of"}]
    changed = found[("ATLAS.SYMBOL.CHANGED", "code.symbol:lib.util.load")]
    assert changed["evidence"]["before"]["content_hash"] != changed["evidence"]["after"]["content_hash"]
    assert changed["resource"]["location"] == {"path": "lib/util.py", "line": 1}


def test_diff_fail_on_and_input_errors(repo, tmp_path, capsys):
    before = _analyse(repo, tmp_path / "a")
    (repo / "lib" / "util.py").write_text("def load(x):\n    return x\n")
    after = _analyse(repo, tmp_path / "b")
    out = tmp_path / "d.paif.json"
    with pytest.raises(SystemExit) as exc:
        main(["diff", str(before), str(after), "--format", "paif", "--output", str(out), "--fail-on", "low"])
    assert exc.value.code == 1
    assert json.loads(out.read_text())["tool"]["name"] == "CodeAtlas"

    with pytest.raises(SystemExit) as exc:
        main(["diff", str(tmp_path / "missing.json"), str(after), "--format", "paif"])
    assert exc.value.code == 2
    assert "codeatlas full --local" in capsys.readouterr().err

    bad = tmp_path / "other.json"
    bad.write_text("{}")
    with pytest.raises(SystemExit) as exc:
        main(["diff", str(bad), str(after)])
    assert exc.value.code == 2
    assert "not a CodeAtlas analysis.json" in capsys.readouterr().err


def test_full_writes_paif_counts(repo, tmp_path):
    _analyse(repo, tmp_path / "a", "--paif")
    doc = json.loads((tmp_path / "a" / "codeatlas.paif.json").read_text())
    _validate(doc)
    counts = {c["resource"]: c["count"] for c in doc["counts"]}
    assert counts["code.files:repo"] == 2
    assert counts["code.symbols:repo"] == 3
    assert doc["scope"]["key"]  # source tree hash: the inbox keeps the latest per tree


def test_inbox_copy(repo, tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    monkeypatch.setenv("PAIF_OUTPUT_DIR", str(inbox))
    _analyse(repo, tmp_path / "a", "--paif")
    assert [p.name.startswith("codeatlas-") for p in inbox.iterdir()] == [True]
