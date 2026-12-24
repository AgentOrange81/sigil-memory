"""Wiki lint (#38)."""
import json

from sigil import graph as graph_mod
from sigil import wiki as wiki_mod
from sigil.cli import main
from sigil.store import Entry, read_entry, write_entry


def _run(capsys, *argv):
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_clean_wiki_lints_clean(cfg):
    graph_mod.add_edge(cfg, "alpha", "depends_on", "beta")
    graph_mod.add_edge(cfg, "alpha", "used_by", "gamma")
    wiki_mod.build(cfg, min_live=2)
    report = wiki_mod.lint(cfg, min_live=2)
    assert report["problems"] == []
    assert report["info"] == []
    assert report["counts"]["live_fork"] == 0


def test_live_fork_is_reported(cfg):
    graph_mod.add_edge(cfg, "alpha", "depends_on", "beta")
    graph_mod.add_edge(cfg, "alpha", "depends_on", "gamma")
    report = wiki_mod.lint(cfg, min_live=2)
    assert report["problems"] == []
    assert any("live fork" in p and "depends_on" in p for p in report["info"])
    assert report["counts"]["live_fork"] == 1


def test_dangling_wikilink(cfg):
    graph_mod.add_edge(cfg, "alpha", "depends_on", "beta")
    graph_mod.add_edge(cfg, "alpha", "used_by", "gamma")
    wiki_mod.build(cfg, min_live=2)
    page = wiki_mod.wiki_dir(cfg) / "entities" / "alpha.md"
    page.write_text(page.read_text() + "\nSee [[no-such-entity]].\n", encoding="utf-8")
    report = wiki_mod.lint(cfg, min_live=2)
    assert any("dangling ref [[no-such-entity]]" in p for p in report["problems"])


def test_closed_history_hub_is_not_orphan(cfg):
    eid = graph_mod.add_edge(cfg, "alpha", "depends_on", "beta")
    graph_mod.materialize(cfg)
    graph_mod.invalidate(cfg, eid)
    report = wiki_mod.lint(cfg, min_live=2)
    assert not any("orphan hub" in p for p in report["problems"])


def test_hub_with_no_edges_is_orphan(cfg):
    graph_mod.add_edge(cfg, "alpha", "depends_on", "beta")
    graph_mod.materialize(cfg)
    ghost = cfg.entities_dir / "pid-3547.md"
    ghost.write_text("---\nentity: pid-3547\nkind: thing\n---\n# pid-3547\n", encoding="utf-8")
    report = wiki_mod.lint(cfg, min_live=2)
    assert any("orphan hub" in p and "pid-3547.md" in p for p in report["problems"])


def test_orphan_wiki_page(cfg):
    graph_mod.add_edge(cfg, "alpha", "depends_on", "beta")
    graph_mod.add_edge(cfg, "alpha", "used_by", "gamma")
    wiki_mod.build(cfg, min_live=2)
    ghost = wiki_mod.wiki_dir(cfg) / "entities" / "ghost.md"
    ghost.write_text("---\nentity: ghost\nkind: thing\nsources: []\n---\n# ghost\n", encoding="utf-8")
    report = wiki_mod.lint(cfg, min_live=2)
    assert any("orphan page" in p and "ghost.md" in p for p in report["problems"])


def test_stale_pruned_source(cfg):
    promoted = read_entry(write_entry(cfg.root, Entry(
        kind="fact", state="promoted", summary="SQLite is the derived index",
        evidence="rm index.db; sigil reindex", importance=0.8,
    )))
    graph_mod.add_edge(cfg, "alpha", "depends_on", "sqlite", note_id=promoted.id)
    graph_mod.add_edge(cfg, "alpha", "used_by", "search")
    wiki_mod.build(cfg, min_live=2)
    write_entry(cfg.root, Entry(
        id=promoted.id, kind="fact", state="pruned",
        summary=promoted.summary, evidence=promoted.evidence, importance=0.8,
    ))
    report = wiki_mod.lint(cfg, min_live=2)
    assert any(f"source {promoted.id} is pruned" in p for p in report["problems"])


def test_stale_superseded_source(cfg):
    old = read_entry(write_entry(cfg.root, Entry(
        kind="fact", state="promoted", summary="the old claim",
        evidence="first measurement", importance=0.8,
    )))
    new = read_entry(write_entry(cfg.root, Entry(
        kind="fact", state="promoted", summary="the corrected claim",
        evidence="second measurement", importance=0.9, supersedes=[old.id],
    )))
    graph_mod.add_edge(cfg, "alpha", "depends_on", "sqlite", note_id=old.id)
    graph_mod.add_edge(cfg, "alpha", "used_by", "search")
    wiki_mod.build(cfg, min_live=2)
    report = wiki_mod.lint(cfg, min_live=2)
    assert any(f"source {old.id} is superseded by {new.id}" in p for p in report["problems"])


def test_missing_source(cfg):
    graph_mod.add_edge(cfg, "alpha", "depends_on", "beta")
    graph_mod.add_edge(cfg, "alpha", "used_by", "gamma")
    wiki_mod.build(cfg, min_live=2)
    page = wiki_mod.wiki_dir(cfg) / "entities" / "alpha.md"
    page.write_text(page.read_text().replace("sources: []", 'sources: ["deadbeef"]'),
                    encoding="utf-8")
    report = wiki_mod.lint(cfg, min_live=2)
    assert any("source deadbeef is missing" in p for p in report["problems"])


def test_cli_wiki_lint_exit_codes(cfg, capsys):
    graph_mod.add_edge(cfg, "alpha", "depends_on", "beta")
    graph_mod.add_edge(cfg, "alpha", "used_by", "gamma")
    wiki_mod.build(cfg, min_live=2)
    code, out, _err = _run(capsys, "--vault", str(cfg.root), "wiki", "lint")
    report = json.loads(out)
    assert code == 0 and report["problems"] == []
    graph_mod.add_edge(cfg, "alpha", "depends_on", "other")
    code, out, _err = _run(capsys, "--vault", str(cfg.root), "wiki", "lint")
    report = json.loads(out)
    assert code == 0 and report["problems"] == []
    assert report["counts"]["live_fork"] >= 1
    assert any("live fork" in line for line in report["info"])
