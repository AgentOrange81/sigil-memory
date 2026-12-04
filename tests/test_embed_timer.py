"""`sigil embed` is safe to run from a timer (#16).

Nothing pending must not touch the endpoint. A refused connection exits 1 and names the URL, so the
unit goes red and the timer retries. A reachable endpoint embeds the pending notes and the vector
count rises. `sigil reindex` is not involved: vectors are derived, and the timer is the writer.
"""
from __future__ import annotations

import urllib.request

from sigil import embed as embed_mod
from sigil import index as index_mod
from sigil.cli import main
from sigil.store import Entry, iter_entries, write_entry

URL = "http://127.0.0.1:9/v1/embeddings"


def _note(cfg, summary: str) -> Entry:
    entry = Entry(kind="conclusion", state="promoted", summary=summary, evidence="fixture")
    write_entry(cfg.root, entry)
    return entry


def _vectors(cfg, model: str = "nomic-embed") -> int:
    c = index_mod.connect(cfg.db_path)
    try:
        return len(embed_mod.load(c, model))
    finally:
        c.close()


def _store(cfg, model: str = "nomic-embed") -> None:
    """Mark every on-disk note embedded, using the same text cmd_embed digests."""
    vectors = {}
    for _path, entry in iter_entries(cfg.root):
        text = embed_mod.entry_text(entry.summary, entry.ask, entry.body)
        if text:
            vectors[entry.id] = (embed_mod.text_digest(text), [1.0, 0.0])
    c = index_mod.connect(cfg.db_path)
    try:
        embed_mod.store(c, model, vectors)
    finally:
        c.close()


def test_nothing_to_embed_exits_0_and_does_not_call_the_endpoint(cfg, monkeypatch, capsys):
    _note(cfg, "already embedded, the timer has nothing to do")
    _store(cfg)

    def explode(*_args, **_kwargs):
        raise AssertionError("embed_texts must not run when nothing is pending")

    monkeypatch.setattr(embed_mod, "embed_texts", explode)
    code = main(["--vault", str(cfg.root), "embed", "--url", URL, "--quiet"])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == "" and captured.err == ""


def test_a_refused_endpoint_exits_1_and_names_the_url(cfg, monkeypatch, capsys):
    _note(cfg, "pending note whose endpoint is down")

    def refuse(url, model, texts, batch=32, timeout=120.0, transport=None):
        # the real client, against the URL cmd_embed was given: connection refused, not a stub error
        urllib.request.urlopen(url, timeout=2)

    monkeypatch.setattr(embed_mod, "embed_texts", refuse)
    before = _vectors(cfg)
    code = main(["--vault", str(cfg.root), "embed", "--url", URL])
    captured = capsys.readouterr()
    assert code == 1, captured.err
    assert URL in captured.err
    assert "1 note still unembedded" in captured.err
    assert _vectors(cfg) == before
    assert "Traceback" not in captured.err


def test_embed_writes_vectors_and_the_count_rises(cfg, monkeypatch, capsys):
    _note(cfg, "a new note the timer should embed")
    before = _vectors(cfg)

    def fake(url, model, texts, batch=32, timeout=120.0, transport=None):
        return [[float(len(text)), 0.25] for text in texts]

    monkeypatch.setattr(embed_mod, "embed_texts", fake)
    code = main(["--vault", str(cfg.root), "embed", "--url", "http://127.0.0.1:8083/v1/embeddings"])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert _vectors(cfg) == before + 1
    assert "1 embedded" in captured.out
