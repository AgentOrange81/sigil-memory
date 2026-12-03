"""A promoted write with no evidence is recorded raw (#10).

The gate lives in the two writers. `write_entry` still accepts the shape, so a note that
arrived some other way stays visible to audit, and `export sft` is unchanged: it emits every
promoted entry that has an ask. An evidence-less request must therefore never land promoted.
"""

from pathlib import Path

from sigil import export as export_mod
from sigil.cli import main
from sigil.mcp import _write
from sigil.store import read_entry

NOTE = "written raw, not promoted: promotion needs evidence"
SUMMARY = "The gateway default is the small model."
ASK = "Which model is the gateway default?"


def test_cli_downgrades_promoted_without_evidence_and_exports_nothing(cfg, capsys):
    code = main(["--vault", str(cfg.root), "write", "--state", "promoted", "--kind", "fact",
                 "--summary", SUMMARY, "--ask", ASK])
    captured = capsys.readouterr()
    assert code == 0
    assert NOTE in captured.err
    path = Path(captured.out.strip())
    entry = read_entry(path)
    assert entry.state == "raw"
    assert entry.evidence == ""
    text = path.read_text(encoding="utf-8")
    assert "state: raw" in text and "evidence:" not in text
    out = cfg.root / "sft.jsonl"
    assert export_mod.export_sft(cfg, out) == 0
    assert out.read_text(encoding="utf-8") == ""


def test_cli_downgrades_whitespace_evidence(cfg, capsys):
    code = main(["--vault", str(cfg.root), "write", "--state", "promoted", "--kind", "fact",
                 "--summary", SUMMARY, "--ask", ASK, "--evidence", "  \t"])
    captured = capsys.readouterr()
    assert code == 0 and NOTE in captured.err
    text = Path(captured.out.strip()).read_text(encoding="utf-8")
    assert "state: raw" in text
    assert "evidence:" not in text


def test_mcp_downgrades_promoted_without_evidence_and_exports_nothing(cfg):
    result = _write(cfg, {"summary": SUMMARY, "kind": "fact", "state": "promoted",
                          "evidence": "", "ask": ASK})
    assert result["state"] == "raw"
    assert result["note"] == NOTE
    entry = read_entry(result["path"])
    assert entry.state == "raw" and entry.evidence == ""
    out = cfg.root / "sft.jsonl"
    assert export_mod.export_sft(cfg, out) == 0
    assert out.read_text(encoding="utf-8") == ""


def test_mcp_downgrades_whitespace_evidence(cfg):
    result = _write(cfg, {"summary": SUMMARY, "state": "promoted", "evidence": " \n ", "ask": ASK})
    assert result["state"] == "raw" and result["note"] == NOTE
    text = Path(result["path"]).read_text(encoding="utf-8")
    assert "state: raw" in text and "evidence:" not in text


def test_writers_keep_promoted_when_evidence_is_present(cfg, capsys):
    code = main(["--vault", str(cfg.root), "write", "--state", "promoted", "--kind", "fact",
                 "--summary", SUMMARY, "--ask", ASK, "--evidence", "gateway config default=small"])
    captured = capsys.readouterr()
    assert code == 0 and NOTE not in captured.err
    assert read_entry(captured.out.strip()).state == "promoted"
    result = _write(cfg, {"summary": "The gateway default is recorded in config.",
                          "state": "promoted", "evidence": "config.toml sets model = small",
                          "ask": ASK})
    assert result["state"] == "promoted"
    assert "note" not in result
