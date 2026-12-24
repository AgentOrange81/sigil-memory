"""Deterministic wiki compile: entity pages from live edges and promoted claims.

The wiki is a view, not a store. Deleting wiki/ and rebuilding must lose nothing that is
not already in notes/ plus live edges. Search still indexes notes/ only.
"""
from __future__ import annotations

import json
import re
import shutil
from collections import defaultdict
from pathlib import Path

from .config import Config
from .graph import hub_stem, identity
from .index import connect
from .store import find_entry, iter_entries, read_entry

WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
SOURCES_RE = re.compile(r"^sources:\s*(\[.*\])\s*$", re.M)
ENTITY_RE = re.compile(r"^entity:\s*(.+?)\s*$", re.M)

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


def lint(cfg: Config, min_live: int = DEFAULT_MIN_LIVE) -> dict:
    """Health check over the compiled wiki and the live graph. No LLM, no writes.

    Returns {problems, info, counts}. problems fail the process (dangling, orphans, stale
    sources). info is fan-out: live forks are reported, never dropped, and do not fail.
    Empty problems means no drift, not that a class was skipped.
    """
    if min_live < 1:
        raise ValueError(f"min_live must be >= 1, got {min_live!r}")
    problems: list[str] = []
    info: list[str] = []
    c = connect(cfg.db_path)
    try:
        ents = list(c.execute("SELECT name, kind, key FROM entities"))
        stems = {row["name"]: hub_stem(row["name"], row["key"]) for row in ents}
        stem_set = set(stems.values())
        edges = list(c.execute("SELECT src, predicate, dst, valid_to FROM edges"))
        live_count: dict[str, int] = defaultdict(int)
        closed_count: dict[str, int] = defaultdict(int)
        forks: dict[tuple[str, str], set[str]] = defaultdict(set)
        for r in edges:
            if r["valid_to"] is None:
                live_count[r["src"]] += 1
                live_count[r["dst"]] += 1
                forks[(r["src"], r["predicate"])].add(r["dst"])
            else:
                closed_count[r["src"]] += 1
                closed_count[r["dst"]] += 1
    finally:
        c.close()

    for (src, predicate), dsts in sorted(forks.items()):
        if len(dsts) < 2:
            continue
        listed = ", ".join(sorted(dsts))
        info.append(f"{src} -{predicate}-> {{{listed}}}: live fork")

    if cfg.entities_dir.exists():
        for path in sorted(cfg.entities_dir.glob("*.md")):
            name = _frontmatter_entity(path.read_text(encoding="utf-8", errors="replace"))
            if name is None:
                continue
            if live_count.get(name, 0) == 0 and closed_count.get(name, 0) == 0:
                problems.append(f"entities/{path.name}: orphan hub (0 live edges)")

    notes = {e.id: e for _p, e in iter_entries(cfg.root)}
    superseded_by: dict[str, str] = {}
    for e in notes.values():
        for old in e.supersedes:
            superseded_by[old] = e.id

    wiki = wiki_dir(cfg)
    pages_dir = wiki / "entities"
    if pages_dir.exists():
        for path in sorted(pages_dir.glob("*.md")):
            text = path.read_text(encoding="utf-8", errors="replace")
            rel = f"wiki/entities/{path.name}"
            name = _frontmatter_entity(text)
            n_live = live_count.get(name or "", 0)
            if name is None or n_live < min_live or name not in stems:
                problems.append(
                    f"{rel}: orphan page (entity gone or below min_live={min_live})"
                )
            problems.extend(_dangling_in(rel, text, stem_set))
            problems.extend(_stale_sources(rel, text, notes, superseded_by))
    index = wiki / "index.md"
    if index.exists():
        problems.extend(_dangling_in("wiki/index.md",
                                     index.read_text(encoding="utf-8", errors="replace"),
                                     stem_set))

    problems.sort()
    info.sort()
    counts = {
        "dangling": sum(1 for p in problems if "dangling ref" in p),
        "orphan_hub": sum(1 for p in problems if "orphan hub" in p),
        "orphan_page": sum(1 for p in problems if "orphan page" in p),
        "live_fork": len(info),
        "stale_source": sum(1 for p in problems if "source " in p),
    }
    return {"problems": problems, "info": info, "counts": counts}


def _frontmatter_entity(text: str) -> str | None:
    m = ENTITY_RE.search(text)
    if not m:
        return None
    return m.group(1).strip() or None


def _dangling_in(rel: str, text: str, stem_set: set[str]) -> list[str]:
    out = []
    for stem in WIKILINK_RE.findall(text):
        if stem not in stem_set:
            out.append(f"{rel}: dangling ref [[{stem}]]")
    return out


def _stale_sources(rel: str, text: str, notes: dict, superseded_by: dict[str, str]) -> list[str]:
    m = SOURCES_RE.search(text)
    if not m:
        return []
    try:
        ids = json.loads(m.group(1))
    except (TypeError, ValueError):
        return [f"{rel}: sources is not a JSON array"]
    if not isinstance(ids, list):
        return [f"{rel}: sources is not a JSON array"]
    out = []
    for raw in ids:
        nid = str(raw)
        entry = notes.get(nid)
        if entry is None:
            out.append(f"{rel}: source {nid} is missing")
            continue
        if entry.state == "pruned":
            out.append(f"{rel}: source {nid} is pruned")
        by = superseded_by.get(nid)
        if by:
            out.append(f"{rel}: source {nid} is superseded by {by}")
    return out
