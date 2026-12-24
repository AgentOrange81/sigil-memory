"""Dataset export.

Three products from one corpus:
  sft.jsonl    chat-format supervised examples, from entries whose ask is known
  dpo.jsonl    preference pairs, from supersedes/invalidations (stale claim vs corrected claim)
  graph/       nodes.jsonl + edges.jsonl, temporal windows preserved

Every record carries provenance so a dataset can be rebuilt byte-for-byte from the vault.
An SFT export also writes a card beside the jsonl: counts, hashes, drop reasons.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import __version__
from . import evidence as evidence_mod
from .config import Config
from .index import connect
from .store import Entry, iter_entries

STRONG_KINDS = frozenset({"command", "path", "url"})


def _meta(e: Entry, **extra) -> dict:
    return {
        "sigil": {
            "entry": e.id, "kind": e.kind, "state": e.state, "agent": e.agent,
            "project": e.project, "session": e.session, "created": e.created,
            "confidence": e.confidence, "importance": e.importance, "source": e.source,
            "evidence_kind": e.evidence_kind, "evidence_bytes": len(e.evidence.encode("utf-8")),
        },
        **extra,
    }


MIN_ASK_CHARS = 20


def _ask_ok(e: Entry) -> bool:
    """A training prompt has to stand alone. "did that fix it" is a turn, not a question:
    pairing it with a distilled answer teaches the model to answer out of nowhere."""
    ask = (e.ask or "").strip()
    return len(ask) >= MIN_ASK_CHARS and len(ask.split()) >= 3


def _answer(e: Entry) -> str:
    parts = [e.summary]
    if e.evidence:
        parts.append(f"Evidence: {e.evidence}")
    body = e.stripped_body()
    if body:
        parts.append(body)
    return "\n\n".join(p for p in parts if p)


def _allowed_kinds(evidence_kinds: set[str] | None, include_claim: bool) -> set[str] | None:
    """None means no kind filter. Default is the re-checkable kinds unless include_claim."""
    if evidence_kinds is not None:
        return evidence_kinds
    if include_claim:
        return None
    return set(STRONG_KINDS)


def card_path(out: Path) -> Path:
    return out.with_name(out.stem + ".card.json")


def export_sft(cfg: Config, out: Path, system: str | None = None,
               evidence_kinds: set[str] | None = None, min_evidence_bytes: int = 0,
               include_claim: bool = False, write_card: bool = True) -> int:
    """promoted entries that record the request they answer become (ask -> answer) pairs.

    Default keeps command/path/url only. `--include-claim` (or include_claim=True) adds claim.
    `--evidence-kind` still overrides. The card beside the jsonl is how a skeptic checks the
    drop counts against `wc -l`.
    """
    allowed = _allowed_kinds(evidence_kinds, include_claim)
    dropped = {"not_eligible": 0, "ask": 0, "evidence_kind": 0, "min_evidence_bytes": 0}
    kind_written: dict[str, int] = {}
    kind_dropped: dict[str, int] = {}
    written_ids: list[str] = []
    n = 0
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for _path, e in iter_entries(cfg.root):
            kind = e.evidence_kind or evidence_mod.classify(e.evidence)
            if e.state != "promoted" or not e.summary:
                dropped["not_eligible"] += 1
                continue
            if not _ask_ok(e):
                dropped["ask"] += 1
                continue
            if allowed is not None and kind not in allowed:
                dropped["evidence_kind"] += 1
                kind_dropped[kind] = kind_dropped.get(kind, 0) + 1
                continue
            if len(e.evidence.encode("utf-8")) < min_evidence_bytes:
                dropped["min_evidence_bytes"] += 1
                continue
            messages = []
            if system:
                messages.append({"role": "system", "content": system})
            messages += [{"role": "user", "content": e.ask},
                         {"role": "assistant", "content": _answer(e)}]
            fh.write(json.dumps({"messages": messages, "meta": _meta(e)}, ensure_ascii=False) + "\n")
            n += 1
            written_ids.append(e.id)
            kind_written[kind] = kind_written.get(kind, 0) + 1
    digest = hashlib.sha256(out.read_bytes()).hexdigest() if out.exists() else ""
    lines = n
    card = {
        "builder": __version__,
        "jsonl": str(out),
        "jsonl_sha256": digest,
        "jsonl_lines": lines,
        "written": n,
        "include_claim": include_claim,
        "evidence_kinds": sorted(allowed) if allowed is not None else None,
        "min_evidence_bytes": min_evidence_bytes,
        "dropped": dropped,
        "evidence_by_kind_written": kind_written,
        "evidence_by_kind_dropped": kind_dropped,
        "source_ids_sha256": hashlib.sha256(
            "\n".join(sorted(written_ids)).encode("utf-8")
        ).hexdigest(),
    }
    if write_card:
        dest = card_path(out)
        dest.write_text(json.dumps(card, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return n


def export_preferences(cfg: Config, out: Path) -> int:
    """supersedes -> (prompt, chosen, rejected). The stale claim is the rejected side.

    This is the export nothing else in the space produces: a memory that changed its mind has
    already labelled which answer was better and why.
    """
    by_id = {e.id: e for _p, e in iter_entries(cfg.root)}
    n = 0
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for _path, e in by_id.items():
            for old_id in e.supersedes:
                old = by_id.get(old_id)
                if old is None:
                    continue
                fh.write(json.dumps({
                    "prompt": e.ask or old.ask or f"What is the current state of {e.project or 'this work'}?",
                    "chosen": _answer(e),
                    "rejected": _answer(old),
                    "meta": _meta(e, superseded=_meta(old)["sigil"], reason=e.evidence),
                }, ensure_ascii=False) + "\n")
                n += 1
    return n


def export_graph(cfg: Config, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    c = connect(cfg.db_path)
    ents = [dict(r) for r in c.execute("SELECT * FROM entities ORDER BY name").fetchall()]
    edges = [dict(r) for r in c.execute("SELECT * FROM edges ORDER BY valid_from").fetchall()]
    c.close()
    with (out_dir / "nodes.jsonl").open("w", encoding="utf-8") as fh:
        for e in ents:
            e["aliases"] = json.loads(e["aliases"] or "[]")
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")
    with (out_dir / "edges.jsonl").open("w", encoding="utf-8") as fh:
        for e in edges:
            e["live"] = e["valid_to"] is None
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")
    return {"nodes": len(ents), "edges": len(edges)}


def dataset_report(cfg: Config) -> dict:
    entries = [e for _p, e in iter_entries(cfg.root)]
    promoted = [e for e in entries if e.state == "promoted"]
    sft = [e for e in promoted if e.summary and _ask_ok(e)]
    with_evidence = [e for e in promoted if e.evidence]
    pairs = sum(len(e.supersedes) for e in promoted)
    c = connect(cfg.db_path)
    live = c.execute("SELECT count(*) FROM edges WHERE valid_to IS NULL").fetchone()[0]
    closed = c.execute("SELECT count(*) FROM edges WHERE valid_to IS NOT NULL").fetchone()[0]
    c.close()
    from . import graph as graph_mod  # local import: graph imports index, so a top-level one cycles
    graph_report = graph_mod.connectivity(cfg)
    # #109: what the evidence IS, so "present" and "re-checkable" stop being the same word
    kinds = {}
    for e in promoted:
        key = e.evidence_kind or "unclassified"
        kinds[key] = kinds.get(key, 0) + 1
    sizes = sorted(len(e.evidence.encode("utf-8")) for e in with_evidence)
    evidence_bytes = {
        "min": sizes[0] if sizes else 0,
        "median": sizes[len(sizes) // 2] if sizes else 0,
        "p90": sizes[int(len(sizes) * 0.9)] if sizes else 0,
        "max": sizes[-1] if sizes else 0,
    }
    return {
        "entries": len(entries),
        "promoted": len(promoted),
        "raw": sum(1 for e in entries if e.state == "raw"),
        "pruned": sum(1 for e in entries if e.state == "pruned"),
        "sft_examples": len(sft),
        "promoted_with_evidence": len(with_evidence),
        "evidence_by_kind": kinds,
        "evidence_bytes": evidence_bytes,
        "preference_pairs": pairs,
        "edges_live": live,
        "edges_closed": closed,
        "edges_by_predicate": graph_report["edges_by_predicate"],
        "graph_nodes": graph_report["nodes"],
        "entries_with_an_edge": graph_report["entries_with_an_edge"],
        "projects": graph_report["projects"],
        "promotion_rate": round(len(promoted) / len(entries), 3) if entries else 0.0,
    }
