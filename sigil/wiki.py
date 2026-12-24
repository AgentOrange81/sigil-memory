"""Deterministic wiki compile: entity pages from live edges and promoted claims.

The wiki is a view, not a store. Deleting wiki/ and rebuilding must lose nothing that is
not already in notes/ plus live edges. Search still indexes notes/ only.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from .config import Config
from .graph import hub_stem, identity
from .index import connect
from .store import find_entry, read_entry

DEFAULT_MIN_LIVE = 2


def wiki_dir(cfg: Config) -> Path:
    return cfg.wiki_dir


def build(cfg: Config, min_live: int = DEFAULT_MIN_LIVE) -> dict:
    """Rewrite wiki/index.md and wiki/entities/*.md from the live graph.

    Returns {pages, min_live, root}. Pages below min_live are not written; leftovers
    from a previous build are deleted.
    """
    if min_live < 1:
        raise ValueError(f"min_live must be >= 1, got {min_live!r}")
    root = wiki_dir(cfg)
    entities_out = root / "entities"
    c = connect(cfg.db_path)
    try:
        ents = list(c.execute("SELECT name, kind, key FROM entities ORDER BY name"))
        stems = {row["name"]: hub_stem(row["name"], row["key"]) for row in ents}
        pages: list[tuple[str, str, int, str]] = []  # stem, name, n_live, body
        for row in ents:
            name = row["name"]
            incidents = list(c.execute(
                "SELECT * FROM edges WHERE valid_to IS NULL AND (src = ? OR dst = ?) "
                "ORDER BY predicate, src, dst, valid_from",
                (name, name),
            ))
            if len(incidents) < min_live:
                continue
            stem = stems[name]
            body = _page(cfg, row, incidents, stems)
            pages.append((stem, name, len(incidents), body))
    finally:
        c.close()

    if root.exists():
        # Keep anything the operator put beside our tree; only entities/ + index.md are ours.
        old = entities_out
        if old.exists():
            shutil.rmtree(old)
        index_path = root / "index.md"
        if index_path.exists():
            index_path.unlink()
    entities_out.mkdir(parents=True, exist_ok=True)
    for stem, _name, _n, body in pages:
        (entities_out / f"{stem}.md").write_text(body, encoding="utf-8")
    (root / "index.md").write_text(_index(pages, min_live), encoding="utf-8")
    return {"pages": len(pages), "min_live": min_live, "root": str(root)}


def _page(cfg: Config, entity, incidents, stems: dict[str, str]) -> str:
    name, kind = entity["name"], entity["kind"]
    graph_lines = []
    for r in incidents:
        arrow = "-->" if r["src"] == name else "<--"
        other = r["dst"] if r["src"] == name else r["src"]
        other_stem = stems.get(other) or hub_stem(other, identity(other))
        start = (r["valid_from"] or "")[:10]
        graph_lines.append(f"- {arrow} `{r['predicate']}` [[{other_stem}]] ({start} → now)")
    claims, sources = _claims(cfg, incidents)
    sources_json = json.dumps(sources, ensure_ascii=False)
    lines = [
        "---",
        f"entity: {name}",
        f"kind: {kind}",
        f"sources: {sources_json}",
        "---",
        "",
        f"# {name}",
        "",
        "## Graph",
        "",
        *graph_lines,
    ]
    if claims:
        lines.extend(["", "## Claims", "", *claims])
    return "\n".join(lines) + "\n"


def _claims(cfg: Config, incidents) -> tuple[list[str], list[str]]:
    seen: set[str] = set()
    rows: list[tuple[str, str]] = []
    for r in incidents:
        nid = (r["note_id"] or "").strip()
        if not nid or nid in seen:
            continue
        seen.add(nid)
        path = find_entry(cfg.root, nid)
        if path is None:
            continue
        entry = read_entry(path)
        if entry.state != "promoted":
            continue
        summary = (entry.summary or "").strip()
        if not summary:
            continue
        rows.append((nid, summary))
    rows.sort(key=lambda item: item[0])
    lines = [f"- [{nid}] {summary}" for nid, summary in rows]
    return lines, [nid for nid, _summary in rows]


def _index(pages: list[tuple[str, str, int, str]], min_live: int) -> str:
    lines = [
        "# Wiki",
        "",
        "Deterministic compile of the live entity graph. Not a second store: "
        "`sigil wiki build` rebuilds this tree from notes and live edges.",
        "",
        f"min_live: {min_live}",
        f"pages: {len(pages)}",
        "",
        "## Entities",
        "",
    ]
    for stem, name, n_live, _body in sorted(pages, key=lambda item: item[0]):
        lines.append(f"- [[{stem}]] ({n_live} live) — {name}")
    if not pages:
        lines.append("(none)")
    return "\n".join(lines) + "\n"
