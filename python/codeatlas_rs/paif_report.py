"""PAIF output for CodeAtlas.

CodeAtlas owns *code structure* in the Data Pipeline Reliability & Quality
family: components, the call graph, and what a pull request changed in them.
Its PAIF findings tell the rest of the family which code a change touched:

* ``codeatlas diff --format paif``: every architecture change between two
  ``analysis.json`` files (removed components and couplings first);
* ``codeatlas full --paif``: files that could not be analysed (the map has a
  blind spot there) plus component and symbol counts.

Resources are ``code.component:<name>`` and ``code.symbol:<qualified name>``.
Each symbol is ``part_of`` ``file:<path>``, the id other tools use for a file,
so a changed DAG file can be lined up with that DAG's other findings.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ._paif import SEVERITIES, PaifDocument, scope_from
from .diff import AnalysisDiff

TOOL = "CodeAtlas"
CATEGORY = "deployment_risk"


def new_document(command: Sequence[str], inputs: Sequence[str]) -> PaifDocument:
    from . import __version__

    return PaifDocument(
        TOOL,
        __version__,
        rule_set_version=__version__,
        command=list(command),
        inputs=[p for p in inputs if p],
        scope=scope_from(mode="snapshot"),
    )


def _symbol(
    doc: PaifDocument,
    rule: str,
    severity: str,
    key: str,
    entry: Mapping[str, Any] | None,
    verb: str,
    evidence: dict[str, Any],
) -> None:
    path, _, qualified = key.partition("|")
    qualified = qualified or key
    entry = entry or {}
    doc.add(
        rule,
        severity,
        CATEGORY,
        f"code.symbol:{qualified}",
        f"{entry.get('type', 'symbol').lower()} {qualified} {verb} ({path})",
        evidence={"method_key": key, **evidence},
        related=[{"id": f"file:{path}", "relation": "part_of"}] if path else None,
        path=path or None,
        line=entry.get("start_line") or None,
    )


def add_diff(doc: PaifDocument, diff: AnalysisDiff, before: Mapping[str, Any], after: Mapping[str, Any]) -> None:
    """One finding per change. Removals can break callers, so they rank higher."""
    old_methods = before.get("methods_index") or {}
    new_methods = after.get("methods_index") or {}
    for name in diff.removed_components:
        doc.add(
            "ATLAS.COMPONENT.REMOVED",
            "medium",
            CATEGORY,
            f"code.component:{name}",
            f"Component {name} was removed; anything that called into it must have moved too",
            recommendation="Check that no pipeline still imports or calls this component.",
        )
    for name in diff.added_components:
        doc.add("ATLAS.COMPONENT.ADDED", "info", CATEGORY, f"code.component:{name}", f"Component {name} was added")
    for relation in diff.added_relations:
        src, _, rest = relation.partition(" -> ")
        doc.add(
            "ATLAS.COUPLING.ADDED",
            "low",
            CATEGORY,
            f"code.component:{src}",
            f"New dependency: {relation}",
            evidence={"relation": relation},
            recommendation="A new coupling widens what a change here can break; confirm it is intended.",
            related=[{"id": f"code.component:{rest.split(' (')[0]}", "relation": "downstream", "distance": 1}],
            discriminator=relation,
        )
    for relation in diff.removed_relations:
        src, _, _ = relation.partition(" -> ")
        doc.add(
            "ATLAS.COUPLING.REMOVED",
            "info",
            CATEGORY,
            f"code.component:{src}",
            f"Dependency removed: {relation}",
            evidence={"relation": relation},
            discriminator=relation,
        )
    for key in diff.removed_methods:
        _symbol(doc, "ATLAS.SYMBOL.REMOVED", "low", key, old_methods.get(key), "was removed", {})
    for key in diff.changed_methods:
        old, new = old_methods.get(key) or {}, new_methods.get(key) or {}
        _symbol(
            doc,
            "ATLAS.SYMBOL.CHANGED",
            "info",
            key,
            new,
            "changed",
            {
                "before": {k: old.get(k) for k in ("start_line", "end_line", "content_hash")},
                "after": {k: new.get(k) for k in ("start_line", "end_line", "content_hash")},
            },
        )
    for key in diff.added_methods:
        _symbol(doc, "ATLAS.SYMBOL.ADDED", "info", key, new_methods.get(key), "was added", {})
    repo = (after.get("metadata") or {}).get("repo_name") or "repo"
    doc.count(f"code.symbols:{repo}", len(new_methods), "output")
    doc.provenance["summary"] = _summary(diff)


def add_analysis(doc: PaifDocument, analysis: Mapping[str, Any], coverage: Mapping[str, Any] | None = None) -> None:
    """Blind spots of the map: files CodeAtlas found but could not analyse."""
    meta = analysis.get("metadata") or {}
    summary = meta.get("file_coverage_summary") or {}
    for item in (coverage or {}).get("not_analyzed_files", []) or []:
        if not isinstance(item, Mapping):
            continue
        path, reason = str(item.get("path", "")), str(item.get("reason", "unknown"))
        if reason == "other":
            continue  # not source code (README, py.typed, data files): no blind spot
        doc.add(
            "ATLAS.COVERAGE.NOT_ANALYZED",
            "info",
            "test_coverage",
            f"file:{path}",
            f"{path} is source code but is not in the architecture map ({reason}); "
            "changes there are invisible to codeatlas diff",
            evidence={"reason": reason},
            path=path,
        )
    repo = meta.get("repo_name") or "repo"
    doc.count(f"code.files:{repo}", int(summary.get("analyzed") or 0), "output")
    doc.count(f"code.symbols:{repo}", len(analysis.get("methods_index") or {}), "output")
    doc.count(f"code.components:{repo}", len(analysis.get("components") or []), "output")
    doc.provenance["coverage"] = summary


def _summary(diff: AnalysisDiff) -> str:
    parts = [
        f"{len(v)} {name}"
        for name, v in (
            ("components added", diff.added_components),
            ("components removed", diff.removed_components),
            ("couplings added", diff.added_relations),
            ("couplings removed", diff.removed_relations),
            ("symbols added", diff.added_methods),
            ("symbols removed", diff.removed_methods),
            ("symbols changed", diff.changed_methods),
        )
        if v
    ]
    return ", ".join(parts) or "no changes"


def exit_code(doc: PaifDocument, fail_on: str) -> int:
    if fail_on == "never":
        return 0
    limit = SEVERITIES.index(fail_on)
    return 1 if any(SEVERITIES.index(f["severity"]) <= limit for f in doc.findings) else 0
