"""CodeAtlas command-line interface.

The deterministic analysis path is delegated to the Rust core (`codeatlas._core`);
this module wires arguments, output writing, and (later) rendering and optional
LLM enrichment.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn

from codeatlas_rs import __version__, _family, analyze_with_call_graph

ANALYSIS_FILENAME = "analysis.json"
FINGERPRINT_FILENAME = "fingerprint.json"
FILE_COVERAGE_FILENAME = "file_coverage.json"
CALL_GRAPH_FILENAME = "call_graph.json"
OUTPUT_DIR_NAME = ".codeatlas"

# The CI exit-code contract shared by the family's gate tools (see "CI Exit
# Codes & Failure Modes" in the README). 0 and 1 are verdicts; 2 means there is
# none, so a run that could not finish never looks like either.
EXIT_PASS = 0
EXIT_VIOLATION = 1
EXIT_ERROR = 2
EXIT_INTERRUPTED = 130


def _fail(message: str) -> NoReturn:
    print(f"codeatlas: {message}", file=sys.stderr)
    raise SystemExit(EXIT_ERROR)


def run_cli(command: Callable[[], int | None]) -> int:
    """Run ``command`` and map everything that is not a verdict to 2.

    Python exits 1 on an uncaught exception, which would read as "the
    architecture changed" in a CI gate.
    """
    try:
        code = command()
        sys.stdout.flush()
        return EXIT_PASS if code is None else code
    except SystemExit:
        raise
    except KeyboardInterrupt:
        print("codeatlas: interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED
    except BrokenPipeError:
        # The reader went away; stop Python failing again when it flushes at exit.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return EXIT_ERROR
    except BaseException as exc:  # a Rust panic is not an Exception
        print(f"codeatlas: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_ERROR


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codeatlas",
        description="Generate architecture maps for codebases",
    )
    parser.add_argument("--version", action="version", version=f"codeatlas {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    full = sub.add_parser("full", help="Run a full analysis on a local repository")
    full.add_argument("--local", type=str, required=True, help="Path to a local repository")
    full.add_argument("--output-dir", type=str, help="Output directory")
    full.add_argument("--project-name", type=str, help="Project name")
    full.add_argument("--depth-cap", type=int, default=3)
    full.add_argument(
        "--render", choices=("md", "html", "mdx", "rst"), help="Render docs after analysis"
    )
    full.add_argument(
        "--paif",
        action="store_true",
        help="Also write codeatlas.paif.json (PAIF findings: unanalysed source files, counts)",
    )
    full.add_argument(
        "--cache",
        action="store_true",
        help="Skip analysis when repository contents are unchanged (content-addressed cache)",
    )

    full.add_argument(
        "--strict",
        action="store_true",
        help="Exit 2 when a source file could not be read in full (default: warn on stderr)",
    )

    render = sub.add_parser("render", help="Render an existing analysis.json")
    render.add_argument("analysis_path", type=str)
    render.add_argument("--format", choices=("md", "html", "mdx", "rst"), default="md")
    render.add_argument("--output-dir", type=str)

    diff = sub.add_parser("diff", help="Compare two analysis.json files")
    diff.add_argument("before", type=str)
    diff.add_argument("after", type=str)
    diff.add_argument("--format", choices=("text", "md", "json", "paif"), default="text")
    diff.add_argument("--output", help="With --format paif: write here instead of stdout")
    diff.add_argument(
        "--fail-on",
        choices=("critical", "high", "medium", "low", "info", "never"),
        default="never",
        help="With --format paif: exit 1 when a finding is at least this severe (default: never)",
    )
    diff.add_argument(
        "--fail-on-change",
        action="store_true",
        help="Exit 1 when any architecture/method change is detected (for CI).",
    )

    query = sub.add_parser("query", help="Query a generated call graph")
    query.add_argument(
        "path",
        type=str,
        help="Repository directory (uses .codeatlas/call_graph.json) or a call_graph.json file",
    )
    query.add_argument("symbol", type=str, help="Fully qualified or simple symbol name")
    query.add_argument(
        "--direction",
        choices=("callers", "callees", "both"),
        default="both",
        help="Which relationships to include",
    )
    query.add_argument("--format", choices=("text", "json"), default="text")

    family_parser = sub.add_parser("family", help=_family.HELP)
    _family.configure_parser(family_parser)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run_cli(lambda: _dispatch(args))


def _dispatch(args: argparse.Namespace) -> int | None:
    if args.command == "family":
        return _family.run_args(args, "CodeAtlas")
    if args.command == "render":
        render_main(
            _analysis=args.analysis_path, _format=args.format, _output_dir=args.output_dir
        )
        return None
    if args.command == "query":
        from codeatlas_rs.query import query_main

        return query_main(
            args.path, args.symbol, direction=args.direction, output_format=args.format
        )
    if args.command == "diff":
        diff_main(
            before=args.before,
            after=args.after,
            output_format=args.format,
            fail_on_change=args.fail_on_change,
            output=args.output,
            fail_on=args.fail_on,
        )
        return None
    run_full(args)
    return None


def diff_main(
    *,
    before: str,
    after: str,
    output_format: str,
    fail_on_change: bool,
    output: str | None = None,
    fail_on: str = "never",
) -> None:
    from codeatlas_rs.diff import (
        diff_analyses,
        load_analysis,
        render_markdown,
        render_text,
    )

    # These only act on PAIF findings. Ignoring them would leave a CI job that
    # looks gated and always passes.
    if output_format != "paif" and (fail_on != "never" or output):
        _fail("diff: --fail-on and --output need --format paif (or use --fail-on-change)")
    try:
        before_analysis = load_analysis(before)
        after_analysis = load_analysis(after)
    except (OSError, ValueError, TypeError) as exc:
        _fail(f"diff: {exc}")
    result = diff_analyses(before_analysis, after_analysis)

    if output_format == "paif":
        from codeatlas_rs import paif_report
        from codeatlas_rs._paif import otel_span

        doc = paif_report.new_document(["codeatlas", "diff", before, after], [before, after])
        with otel_span("codeatlas.diff", doc):
            paif_report.add_diff(doc, result, before_analysis, after_analysis)
        try:
            doc.write(output)
        except OSError as exc:
            _fail(f"diff: {exc}")
        code = paif_report.exit_code(doc, fail_on)
        if fail_on_change and result.has_changes:
            code = EXIT_VIOLATION
        if code:
            raise SystemExit(code)
        return
    if output_format == "json":
        print(json.dumps(result.to_dict(), indent=2))
    elif output_format == "md":
        print(render_markdown(result))
    else:
        print(render_text(result))

    if fail_on_change and result.has_changes:
        raise SystemExit(EXIT_VIOLATION)


def run_full(args: argparse.Namespace) -> None:
    repo_path = Path(args.local).resolve()
    if not repo_path.is_dir():
        _fail(f"not a directory: {args.local}")

    output_dir = Path(args.output_dir) if args.output_dir else repo_path / OUTPUT_DIR_NAME
    output_dir.mkdir(parents=True, exist_ok=True)

    cache = None
    cache_key = None
    if args.cache:
        from codeatlas_rs.cache import AnalysisCache, repo_fingerprint

        cache = AnalysisCache(output_dir / "cache")
        cache_key = repo_fingerprint(repo_path)
        cached = cache.load(cache_key)
        if cached is not None:
            _atomic_write(output_dir / ANALYSIS_FILENAME, cached.analysis_json)
            _atomic_write(output_dir / FINGERPRINT_FILENAME, cached.fingerprint_json)
            _atomic_write(output_dir / FILE_COVERAGE_FILENAME, cached.file_coverage_json)
            print(f"Analysis unchanged; reused cache for {cache_key[:12]}")
            if args.paif:
                _write_full_paif(
                    args,
                    output_dir,
                    json.loads(cached.analysis_json),
                    json.loads(cached.file_coverage_json),
                )
            if args.render:
                render_main(_analysis=str(output_dir / ANALYSIS_FILENAME), _format=args.render)
            _report_blind_spots(json.loads(cached.file_coverage_json), strict=args.strict)
            return

    (
        analysis_json,
        fingerprint_json,
        file_coverage_json,
        call_graph_json,
    ) = analyze_with_call_graph(
        str(repo_path), project_name=args.project_name, depth_cap=args.depth_cap
    )

    analysis = json.loads(analysis_json)
    _maybe_enrich(analysis)
    analysis_json = json.dumps(analysis, indent=2)

    _atomic_write(output_dir / ANALYSIS_FILENAME, analysis_json)
    _atomic_write(output_dir / FINGERPRINT_FILENAME, fingerprint_json)
    _atomic_write(output_dir / FILE_COVERAGE_FILENAME, file_coverage_json)
    _atomic_write(output_dir / CALL_GRAPH_FILENAME, call_graph_json)
    if cache is not None and cache_key is not None:
        from codeatlas_rs.cache import CacheEntry

        cache.store(CacheEntry(cache_key, analysis_json, fingerprint_json, file_coverage_json))

    print(f"Analysis written to {output_dir / ANALYSIS_FILENAME}")
    if args.paif:
        _write_full_paif(args, output_dir, analysis, json.loads(file_coverage_json))

    if args.render:
        render_main(_analysis=str(output_dir / ANALYSIS_FILENAME), _format=args.render)
    _report_blind_spots(json.loads(file_coverage_json), strict=args.strict)


def _report_blind_spots(coverage: dict, *, strict: bool) -> None:
    """Name the source files the map does not fully cover.

    Not fatal by default: the grammars also reject some valid, newer syntax.
    """
    files = [f"{path} (syntax error)" for path in coverage.get("partially_parsed_files", [])]
    files += [
        f"{item['path']} ({item['reason']})"
        for item in coverage.get("not_analyzed_files", [])
        if item.get("reason") != "other"  # not source code
    ]
    if not files:
        return
    shown = ", ".join(files[:10]) + (f", and {len(files) - 10} more" if len(files) > 10 else "")
    message = f"{len(files)} source file(s) not fully analyzed, so symbols may be missing: {shown}"
    if strict:
        _fail(message)
    print(f"codeatlas: warning: {message}", file=sys.stderr)


def _write_full_paif(args: argparse.Namespace, output_dir: Path, analysis: dict, coverage: dict) -> None:
    from codeatlas_rs import paif_report

    doc = paif_report.new_document(["codeatlas", *sys.argv[1:]], [])
    doc.scope["key"] = analysis.get("metadata", {}).get("source_tree_hash")
    paif_report.add_analysis(doc, analysis, coverage)
    path = output_dir / "codeatlas.paif.json"
    try:
        doc.write(str(path))
    except OSError as exc:
        _fail(str(exc))
    print(f"PAIF findings written to {path}")


def _maybe_enrich(analysis: dict) -> None:
    from codeatlas_rs.llm import LLMError, enrich, resolve_config

    if resolve_config() is None:
        return
    try:
        enrich(analysis)
    except LLMError as exc:
        if exc.kind in ("auth", "quota"):
            _fail(str(exc))
        print(f"codeatlas: LLM enrichment failed, keeping deterministic names: {exc}", file=sys.stderr)


def render_main(
    _analysis: str | None = None, _format: str = "md", _output_dir: str | None = None
) -> None:
    if _analysis is None:
        parser = argparse.ArgumentParser(prog="codeatlas-render")
        parser.add_argument("analysis_path")
        parser.add_argument("--format", default="md", choices=("md", "html", "mdx", "rst"))
        parser.add_argument("--output-dir")
        args = parser.parse_args()
        _analysis = args.analysis_path
        _format = args.format
        _output_dir = args.output_dir

    analysis = Path(_analysis)
    if not analysis.is_file():
        _fail(f"render: analysis file not found: {_analysis}")

    output_dir = Path(_output_dir) if _output_dir else analysis.parent

    from codeatlas_rs.render import render

    written = render(_format, analysis, output_dir)
    for path in written:
        print(f"Rendered {path}")


def render_entry() -> int:
    """Console entry point for ``codeatlas-render``."""
    return run_cli(render_main)


def _atomic_write(path: Path, content: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


if __name__ == "__main__":
    sys.exit(main())
