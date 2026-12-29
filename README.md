# CodeAtlas

<!-- badges:start -->
[![PyPI Version](https://img.shields.io/pypi/v/codeatlas-rs?logo=pypi&logoColor=white)](https://pypi.org/project/codeatlas-rs/)
[![PyPI Downloads](https://img.shields.io/pypi/dm/codeatlas-rs?label=downloads%2Fmonth&logo=pypi&logoColor=white)](https://pypistats.org/packages/codeatlas-rs)
[![Python Versions](https://img.shields.io/badge/python-3.9%2B-blue?logo=python&logoColor=white)](https://pypi.org/project/codeatlas-rs/)
[![License](https://img.shields.io/github/license/Mullassery/CodeAtlas)](https://github.com/Mullassery/CodeAtlas/blob/main/LICENSE)

[![CI](https://github.com/Mullassery/CodeAtlas/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Mullassery/CodeAtlas/actions/workflows/ci.yml)
[![Rust](https://img.shields.io/badge/rust-stable-orange.svg)](https://www.rust-lang.org/)

[![GitHub Stars](https://img.shields.io/github/stars/Mullassery/CodeAtlas?style=social)](https://github.com/Mullassery/CodeAtlas/stargazers)
[![GitHub Forks](https://img.shields.io/github/forks/Mullassery/CodeAtlas?style=social)](https://github.com/Mullassery/CodeAtlas/forks)
[![Last Commit](https://img.shields.io/github/last-commit/Mullassery/CodeAtlas)](https://github.com/Mullassery/CodeAtlas/commits/main)
[![Open Issues](https://img.shields.io/github/issues/Mullassery/CodeAtlas)](https://github.com/Mullassery/CodeAtlas/issues)
<!-- badges:end -->

Rust-native architecture maps for codebases. CodeAtlas scans a repository, extracts symbols and
relationships with deterministic static analysis (tree-sitter), groups code into components, and
documents the architecture as `analysis.json`, Markdown/Mermaid, HTML (Cytoscape), MDX, or
reStructuredText. An optional LLM step names and describes components.

## CI Exit Codes & Failure Modes

`PyDependencyCheck`, `PyTaskWireCheck`, `CodeAtlas` and `PyBeamGuard` use the same exit codes:

| Code | Meaning | In CI |
| --- | --- | --- |
| `0` | **Pass**: the check covered all its inputs and nothing reached the threshold | Continue |
| `1` | **Policy violation**: the check covered all its inputs and a finding reached the threshold | Fix the finding |
| `2` | **No verdict**: bad flag or config, missing or unreadable input, parse error, failed lookup, or crash | Fix the run |
| `130` | Interrupted (`Ctrl-C`) | Run again |

- `2` wins over `1`: if part of the input could not be checked, the result is `2` even when there are findings.
- Settings that relax the threshold, such as `--fail-on never`, turn off `1`, never `2`.
- An input you name but that is missing is an error. It is not treated as empty.

In CodeAtlas:

- **`1`**: `diff --fail-on-change` or `diff --fail-on` found a change that matters, or `codeatlas-bundle check` found a stale bundle.
- **`2`**: a missing or invalid `analysis.json`, an unreadable source file, a `query` that matches nothing, or a language-model login or quota error (quota used to exit `3`).
- **Can still be `0`**: `full` warns on stderr about files it could only partly parse, or skipped for size, and carries on. Add `--strict` to make those exit `2`.

## What works today

- `codeatlas full --local <repo>` produces `.codeatlas/analysis.json` + `fingerprint.json`
  (schema-compatible output) with deterministic, directory-derived component names.
- `codeatlas-render` (or `--render md|html|mdx|rst`) renders overview + per-component docs, with a
  manifest that reconciles stale files and refuses to overwrite unowned files.
- Optional component naming/description via an OpenAI-compatible provider (OpenAI, Ollama,
  OpenRouter, DeepSeek, LiteLLM, LM Studio). Without a provider, analysis still succeeds with
  deterministic names.
- Languages: **Python**, **Rust**, **Go**, **JavaScript/TypeScript**, **Java**,
  **PHP**, **C#**, and **Kotlin** (`.kt`/`.kts`, tree-sitter).

## Quick start

```bash
pip install codeatlas-rs
codeatlas full --local /path/to/repo
codeatlas full --local /path/to/repo --render md
codeatlas-render /path/to/repo/.codeatlas/analysis.json --format html
codeatlas diff old/.codeatlas/analysis.json new/.codeatlas/analysis.json --fail-on-change
```

Output is written to `<repo>/.codeatlas/`. Configure an optional provider via
`OPENAI_API_KEY` (+ `OPENAI_BASE_URL`, `AGENT_MODEL`); see `codeatlas_rs.llm`.

**Wheels:** `codeatlas-rs` ships `abi3-py39` wheels, so one wheel covers
CPython 3.9+. The release workflow builds manylinux (x86_64/aarch64),
musllinux (x86_64/aarch64), macOS universal2, and Windows x86_64 wheels plus
an sdist. Each wheel is installed and imported before upload. PyPI ships a macOS arm64 wheel + sdist; the remaining targets are built and
smoke-tested by the release workflow and reach PyPI when its upload job runs.

## PR architecture diff

`codeatlas diff` compares two architecture maps, and
`.github/actions/architecture-diff` runs it as a PR check. See
[`docs/PR_DIFF.md`](docs/PR_DIFF.md).

## Query the call graph

`codeatlas full` also writes `.codeatlas/call_graph.json` with the merged
symbols and call/reference edges. Query it locally without re-analysis or an
LLM:

```bash
codeatlas query /path/to/repo helper
codeatlas query /path/to/repo helper --direction callers --format json
```

`analysis.json` keeps its established schema; the call graph is a sidecar so
local agents and editors can fetch precise symbol context. See
[`docs/CALL_GRAPH_QUERY.md`](docs/CALL_GRAPH_QUERY.md) for the schema and the
Python API.

## Audit findings

The 2026-10-19 implementation audit — including the Java extractor work,
verification results, and remaining gaps — is recorded in
[`docs/internal/AUDIT_FINDINGS.md`](docs/internal/AUDIT_FINDINGS.md).

## Status & roadmap

The deterministic core is implemented end-to-end (discovery → tree-sitter extraction → cross-file
resolution → clustering → `analysis.json` → rendering). Ambiguous cross-file calls are resolved by
the caller's imports before the unique-simple-name fallback. See `docs/FEATURE_PARITY.md` for what is
implemented vs. deferred, and `docs/IMPLEMENTATION_ROADMAP.md` for the milestone plan. Documented
limitations: tree-sitter resolution is intentionally simpler than an LSP pipeline
(`docs/audit/KNOWN_GAPS.md`) and clustering is a simplified deterministic directory partition.

## What is tested

**Well**: automated tests run the real code, including failures, against the real database or service it needs. **Partly**: only some paths are tested, or a local stand-in replaces the outside service. **No**: no automated test runs it. Try anything not marked **Well** with your own setup before you rely on it.

| Area | Tested | How | Not tested |
|---|---|---|---|
| Reading code and building the map | **Well** | 48 Rust tests, and small sample projects | Very large repositories |
| Markdown and HTML output, cache | **Well** | Python tests | No known gap |
| Pull request comparison, queries | **Partly** | Python tests | Large real pull requests |
| CI exit codes | **Well** | Tests run the command on missing, broken and unreadable input | Windows |
| Names and descriptions by a language model | **Partly** | Stand-ins | A real provider |
| RST output | **No** | No test | No known gap |

Last checked: 2026-12-29.

## Bundle into any repository

`codeatlas-bundle` versions the architecture map inside a repository: it runs the analysis, renders
the docs, and (optionally) commits them so the map evolves with the code. See
[`packages/codeatlas-bundle`](packages/codeatlas-bundle).

```bash
pip install codeatlas-rs codeatlas-bundle
cd my-repo && codeatlas-bundle init && codeatlas-bundle build --commit
```

## Layout

- `crates/core` — pure-Rust analysis engine (no Python, no network, no LLM).
- `crates/py` — PyO3 bindings (`codeatlas_rs._core`).
- `python/codeatlas_rs` — the Python wrapper (CLI, rendering, optional LLM).
- `packages/codeatlas-bundle` — pure-Python package that bundles the docs into other repositories.

## Development

```bash
# Rust core (no Python needed)
cargo test -p codeatlas-core

# Rust workspace (needs a Python with a shared library, e.g. `export PYO3_PYTHON=$(which python3.12)`)
cargo build --workspace && cargo test --workspace
cargo clippy --workspace --all-targets -- -D warnings
cargo fmt --all --check

# Python package
maturin build --release --interpreter python3.12 --out dist
maturin develop --interpreter python3.12
python -m pytest tests
```

Requires Rust (stable) and Python 3.9+ (3.12 recommended), with `maturin` for the Python package.

## Known issues and deferred work

**Blocked / failed:**
- None. The Kotlin extractor now ships via `tree-sitter-kotlin-ng` (compatible
  with tree-sitter 0.25). Import-scoped call resolution now disambiguates duplicate
  simple names; full LSP-grade type resolution remains deferred for all languages.

**Rejected / deferred:**
- Chat UI; LSP-level resolution now.

Full shipped/blocked/rejected detail: [`docs/internal/QUEUE_STATUS.md`](docs/internal/QUEUE_STATUS.md).

## Which family tools are here: `codeatlas family`

CodeAtlas is one of the 16 tools of the Data Pipeline Reliability & Quality family, which hand
findings to each other as PAIF 1.0 files ([who owns what](https://github.com/Mullassery/PyTaskWireCheck/blob/main/docs/family/ownership.md)).
`codeatlas family` shows, from what is on this machine:

- which of the other tools are installed (in this Python environment, or on `PATH`), their
  versions and what each one covers; a tool found on `PATH` that cannot run is reported as
  broken, with the reason;
- which pipeline phases none of the installed tools covers, and which tool would;
- each tool's newest report in the findings inbox (`PAIF_OUTPUT_DIR`, or `--inbox DIR`):
  when it ran, which command, and how many findings of each severity.

```bash
codeatlas family              # readable report
codeatlas family --json       # family-report/1 JSON
codeatlas family --no-probe   # do not run '<tool> --version' on the tools found
```

It exits 0, or 2 when `--inbox` names a directory that does not exist. Every PAIF report CodeAtlas writes carries the
same view, without running anything, under `provenance.family`; `PAIF_FAMILY=0` leaves it
out.

## License

MIT. See `LICENSE` and `NOTICE`.
## Incremental workflow cache

`codeatlas full --cache` fingerprints repository source content (git HEAD/status
plus file metadata) and reuses the previous analysis when nothing changed:

```bash
codeatlas full --local . --cache --render md
```

The first run stores analysis/fingerprint/coverage under `.codeatlas/cache/`;
subsequent unchanged runs skip the Rust pipeline and reuse the artifacts. This
is a whole-repository workflow cache, not per-file re-analysis.

