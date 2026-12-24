"""SQLite index: full-text search over entries plus the temporal graph tables."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .store import Entry, iter_entries

#: The schema version of this db, carried in `PRAGMA user_version`. A db written by an older
#: sigil has a lower number. The index is derived from the markdown, so an old db is a rebuild
#: away from being current - never a vault that cannot be opened (#23).
#:
#: v3 adds `entries.supersedes`: the ids an entry corrects, copied from the note frontmatter at
#: reindex. It is what lets retrieval rank a corrected claim below its correction. A db written
#: before v3 is a DERIVED index with a column missing, so it is rebuilt from the markdown, which is
#: the truth anyway.
SCHEMA_VERSION = 3

#: TABLES FIRST, and no index in here: an index on a column that the migration has not added yet
#: is the crash that made every command die on a vault written before the identity key.
TABLES_SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS entries(
  id TEXT PRIMARY KEY, path TEXT NOT NULL, kind TEXT, state TEXT, agent TEXT, project TEXT,
  session TEXT, created TEXT, confidence REAL, importance REAL, ask TEXT, summary TEXT,
  evidence TEXT, body TEXT, model TEXT, evidence_kind TEXT, supersedes TEXT);

CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
  summary, ask, evidence, body, content='entries', content_rowid='rowid',
  tokenize='porter unicode61');

CREATE TABLE IF NOT EXISTS entities(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, kind TEXT DEFAULT 'thing',
  aliases TEXT DEFAULT '[]', created TEXT, key TEXT);

CREATE TABLE IF NOT EXISTS edges(
  id INTEGER PRIMARY KEY, src TEXT NOT NULL, predicate TEXT NOT NULL, dst TEXT NOT NULL,
  note_id TEXT, confidence REAL DEFAULT 1.0, valid_from TEXT, valid_to TEXT,
  UNIQUE(src, predicate, dst, valid_from));
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT);

-- unix epoch of the last reindex or rebuild. Search compares note and entity mtimes to it (#18).
CREATE TABLE IF NOT EXISTS meta(
  indexed_at REAL NOT NULL);
"""

#: INDEXES LAST, once every column they name exists.
INDEXES_SCHEMA = """
CREATE INDEX IF NOT EXISTS entities_key ON entities(key);
CREATE INDEX IF NOT EXISTS edges_src ON edges(src);
CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst);
"""

#: The old name, kept so anything that reached for it still finds the tables.
SCHEMA = TABLES_SCHEMA


def _migrate(c: sqlite3.Connection) -> None:
    """Add the columns an older db is missing, before any index needs them.

    A db written before the identity key existed has no `key` column, and `CREATE INDEX
    entities_key` on it raises `no such column: key`. The old `connect()` ran the whole schema
    script - indexes included - and only then asked whether the column existed, so the migration
    was unreachable exactly when it was needed and every command died on an old vault (#23).
    The order is now: tables, then columns, then indexes. The keys are backfilled here, so the
    db is usable the moment `connect()` returns.
    """
    cols = {r[1] for r in c.execute("PRAGMA table_info(entities)")}
    if "key" not in cols:
        c.execute("ALTER TABLE entities ADD COLUMN key TEXT")
    # #110: the model that wrote an entry arrived after the first vaults did. The column is nullable,
    # so an older row simply has no answer — which is the truth.
    entry_cols = {r[1] for r in c.execute("PRAGMA table_info(entries)")}
    if "model" not in entry_cols:
        c.execute("ALTER TABLE entries ADD COLUMN model TEXT")
    if "evidence_kind" not in entry_cols:
        c.execute("ALTER TABLE entries ADD COLUMN evidence_kind TEXT")
    # v3: the ids an entry corrects. Nullable, so a row from before the column simply has none —
    # which is the truth until the index is rebuilt from the markdown.
    if "supersedes" not in entry_cols:
        c.execute("ALTER TABLE entries ADD COLUMN supersedes TEXT")
    from .graph import identity  # local import: graph imports index, so a top-level one cycles
    for row in c.execute("SELECT id, name FROM entities WHERE key IS NULL OR key = ''").fetchall():
        c.execute("UPDATE entities SET key = ? WHERE id = ?", (identity(row["name"]), row["id"]))


def refresh_if_stale(cfg) -> str | None:
    """A db written by an older schema is DERIVED: rebuild it from the markdown, never migrate it.

    Migration leaves rows whose display names no longer resolve (#37): `_migrate` backfills `key` while
    the entity keeps its old `name` spelling, so `resolve()` returns the canonical form and the join
    finds nothing — an old vault opens without crashing and silently reports an empty graph, which is
    better than the crash it used to be and worse than the truth. Rebuilding deletes that class of bug
    instead of fixing one instance; the price is a few milliseconds on a vault whose index was already
    wrong.

    Returns a one-line description of what happened, or None when the db is current (or absent).
    """
    db = Path(cfg.db_path)
    if not db.exists():
        return None
    try:
        probe = sqlite3.connect(db)
        try:
            version = probe.execute("PRAGMA user_version").fetchone()[0]
        finally:
            probe.close()
    except sqlite3.DatabaseError:
        version = 0  # unreadable is worse than old: rebuild it too
    if version >= SCHEMA_VERSION:
        return None
    for suffix in ("", "-wal", "-shm"):
        Path(str(db) + suffix).unlink(missing_ok=True)
    n = reindex(cfg.root, db)
    from . import graph as graph_mod  # local import: graph imports index, so a top-level one cycles
    report = graph_mod.rebuild(cfg)
    graph_mod.materialize(cfg)
    # rebuild and materialize write notes and entity hubs after reindex stamped indexed_at
    record_indexed_at(cfg.root, db)
    return (f"index schema v{version} -> v{SCHEMA_VERSION}: rebuilt from markdown "
            f"({n} entries, {report['edges']} edges)")


def connect(db: str | Path) -> sqlite3.Connection:
    db = Path(db)
    db.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    c.executescript(TABLES_SCHEMA)
    _migrate(c)
    c.executescript(INDEXES_SCHEMA)
    c.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    c.commit()
    return c


def row_to_entry(row: sqlite3.Row) -> Entry:
    return Entry(
        id=row["id"], kind=row["kind"], state=row["state"], agent=row["agent"],
        project=row["project"], session=row["session"], created=row["created"],
        confidence=row["confidence"] or 0.0, importance=row["importance"] or 0.0,
        ask=row["ask"] or "", summary=row["summary"] or "", evidence=row["evidence"] or "",
    )


def reindex(root: str | Path, db: str | Path) -> int:
    rows = list(iter_entries(root))
    c = connect(db)
    with c:
        c.execute("DELETE FROM entries")
        c.execute("INSERT INTO entries_fts(entries_fts) VALUES('delete-all')")
        for path, e in rows:
            c.execute(
                "INSERT OR REPLACE INTO entries(id,path,kind,state,agent,project,session,created,"
                "confidence,importance,ask,summary,evidence,body,model,evidence_kind,supersedes) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (e.id, str(Path(path).relative_to(Path(root))), e.kind, e.state, e.agent, e.project,
                 e.session, e.created, e.confidence, e.importance, e.ask, e.summary, e.evidence, e.body,
                 e.model, e.evidence_kind, json.dumps(e.supersedes) if e.supersedes else ""),
            )
        c.execute("INSERT INTO entries_fts(rowid, summary, ask, evidence, body) "
                  "SELECT rowid, summary, ask, evidence, body FROM entries")
        _write_indexed_at(c, max(time.time(), newest_mtime(root)))
    c.close()
    return len(rows)


def newest_mtime(root: str | Path) -> float:
    """The newest mtime under notes/ and entities/, or 0 when neither directory exists.

    A directory mtime moves when a file is added or removed; a content edit moves the file.
    Both have to count, or a hand edit of a summary stays invisible and a deletion stays indexed.
    """
    latest = 0.0
    root = Path(root)
    for name in ("notes", "entities"):
        base = root / name
        try:
            latest = max(latest, base.stat().st_mtime)
        except OSError:
            continue
        stack = [base]
        while stack:
            current = stack.pop()
            try:
                iterator = os.scandir(current)
            except OSError:
                continue
            with iterator:
                for entry in iterator:
                    try:
                        latest = max(latest, entry.stat(follow_symlinks=False).st_mtime)
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                    except OSError:
                        continue
    return latest


def _write_indexed_at(c: sqlite3.Connection, at: float) -> None:
    c.execute("DELETE FROM meta")
    c.execute("INSERT INTO meta(indexed_at) VALUES(?)", (at,))


def record_indexed_at(root: str | Path, db: str | Path) -> None:
    """Stamp the index current as of every note and entity file visible right now.

    `reindex` stamps at its own end, and then a rebuild writes closures and entity hubs that are
    newer than that stamp. Without this second write the next search would treat those files as a
    hand edit and rebuild again (#18).
    """
    at = max(time.time(), newest_mtime(root))
    c = connect(db)
    try:
        with c:
            _write_indexed_at(c, at)
    finally:
        c.close()


def _indexed_at(db: str | Path) -> float | None:
    """The stored epoch, or None when the db or the stamp is absent. Raises if the db is locked."""
    db = Path(db)
    if not db.exists():
        return None
    probe = sqlite3.connect(db)
    try:
        table = probe.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone()
        if table is None:
            return None
        row = probe.execute("SELECT indexed_at FROM meta LIMIT 1").fetchone()
    finally:
        probe.close()
    if row is None or row[0] is None:
        return None
    return float(row[0])


def _is_locked(exc: sqlite3.OperationalError) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def refresh_if_edited(cfg) -> str | None:
    """Reindex when a note or an entity file is newer than `meta.indexed_at` (#18).

    `refresh_if_stale` only compares `PRAGMA user_version`, so on a current schema it is dead code
    for drift, and nothing on the search path opened the notes directory. A hand edit — including
    the promotion-by-frontmatter the docs describe — changed the file and left the index behind.

    A concurrent reindex holds the write lock. That must not fail the search, so a locked database
    leaves the existing index in place and returns None.

    Returns one line when it rebuilt, else None.
    """
    root, db = cfg.root, cfg.db_path
    try:
        newest = newest_mtime(root)
        current = _indexed_at(db)
    except sqlite3.OperationalError as exc:
        if _is_locked(exc):
            return None
        raise
    if current is not None and newest <= current:
        return None
    if newest <= 0 and current is None:
        return None
    try:
        n = reindex(root, db)
        from . import graph as graph_mod  # local import: graph imports index, so a top-level one cycles
        report = graph_mod.rebuild(cfg)
        graph_mod.materialize(cfg)
        record_indexed_at(root, db)
    except sqlite3.OperationalError as exc:
        if _is_locked(exc):
            return None
        raise
    return (f"notes newer than the index: reindexed {n} entries, "
            f"rebuilt {report['edges']} edges")


def _tokens(q: str) -> list[str]:
    return [t for t in "".join(ch if ch.isalnum() else " " for ch in q).split() if t]


def _fts_query(q: str) -> str:
    toks = _tokens(q)
    if not toks:
        return ""
    # the * must be outside the quotes: '"markdo*"' is a literal phrase, '"markdo"*' is a prefix
    return " AND ".join([f'"{t}"' for t in toks[:-1]] + [f'"{toks[-1]}"*'])


def _fts_query_or(q: str) -> str:
    """The same terms, ORed. BM25 ranks what comes back, so a query that shares words with a
    note still finds that note - the fallback for a question-shaped query, where one word
    ("why", "did", "fail") is in no note at all (#25)."""
    toks = _tokens(q)
    if not toks:
        return ""
    return " OR ".join([f'"{t}"' for t in toks[:-1]] + [f'"{toks[-1]}"*'])


#: bm25 weights, one per FTS column, in schema order: (summary, ask, evidence, body). FTS5 scores a
#: match wherever it lands, so before this an entry whose BODY happened to contain the query words
#: outranked the entry whose SUMMARY was the answer — the measured symptom was a hardware question
#: answered with a pasted transcript at rank 1 (#31). The summary is the entry's retrieval handle and
#: weighs most; `ask` next (it is the question the entry answers, which is what an agent's query looks
#: like), then evidence, then body. Tuned against `benchmarks/sweep_retrieval.py` (synthetic, 100
#: queries) and `benchmarks/live_queries.py` (the ten hand-judged questions that found the defect):
#: synthetic R@5 0.640 / R@10 0.900 / MRR 0.318 against 0.640 / 0.870 / 0.320 for the unweighted
#: baseline, and live rank-1 correct 9/10 against 5/10. A sharper weight set scored higher on the live
#: set and worse on the harness; the harness wins ties because ten hand-judged questions overfit.
COLUMN_WEIGHTS = {"summary": 10.0, "ask": 4.0, "evidence": 2.0, "body": 0.5}

#: How far past the caller's `limit` each query shape may scan before the thin-AND top-up. Wide enough
#: that a relevant OR hit does not have to be in the first `limit` of the loose ranking, narrow enough
#: that the cost stays a handful of rows on a corpus of thousands.
CANDIDATE_WINDOW = 4


def _scan(c: sqlite3.Connection, match: str, where: list[str], params: list, limit: int) -> list[dict]:
    """One bm25 query with the column weights applied. `match` is a whole FTS expression."""
    clauses = ["entries_fts MATCH ?"] + where
    sql = ("SELECT e.*, snippet(entries_fts, 0, '<<', '>>', '…', 14) AS snip, "
           "bm25(entries_fts, ?, ?, ?, ?) AS score "
           "FROM entries_fts JOIN entries e ON e.rowid = entries_fts.rowid "
           "WHERE " + " AND ".join(clauses) + " ORDER BY score LIMIT ?")
    weights = [COLUMN_WEIGHTS["summary"], COLUMN_WEIGHTS["ask"], COLUMN_WEIGHTS["evidence"],
               COLUMN_WEIGHTS["body"]]
    return [dict(r) for r in c.execute(sql, weights + [match] + params + [limit]).fetchall()]


_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def time_bound(value: str, *, upper: bool) -> tuple[str, str]:
    """Turn a `--since` / `--until` value into (sql operator, ISO instant) over `entries.created`.

    A bare date names a DAY, not an instant — that is the whole point of the flag. `since 2026-10-01`
    starts at 00:00:00Z; `until 2026-10-29` runs THROUGH the 29th, so it becomes a `< next midnight`
    bound rather than `<= 00:00`. Getting this backwards silently drops a day, and every entry in a
    working vault is created in the afternoon.
    """
    raw = (value or "").strip()
    if not raw:
        raise ValueError("empty time bound")
    try:
        if _DAY_RE.match(raw):
            start = datetime.strptime(raw, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            if upper:
                return "<", (start + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
            return ">=", start.strftime("%Y-%m-%dT%H:%M:%SZ")
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(
            f"{raw!r} is not a date or an ISO instant — use 2026-10-01 or 2026-10-01T12:30:00Z") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    instant = parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return ("<" if upper else ">="), instant


def superseded_by_map(c: sqlite3.Connection) -> dict[str, str]:
    """{the id of a superseded entry: the id of the entry that supersedes it}.

    An entry names the entries it corrects in its `supersedes` frontmatter, and the index copies
    that list at reindex — the markdown is the truth, the db is derived. A correction that does not
    itself match the query still demotes the claim it corrects: the claim is history either way.
    """
    out: dict[str, str] = {}
    for row in c.execute("SELECT id, supersedes FROM entries "
                         "WHERE supersedes IS NOT NULL AND supersedes != ''"):
        try:
            targets = json.loads(row["supersedes"])
        except (TypeError, ValueError):
            continue
        if isinstance(targets, str):
            targets = [targets]
        for target in targets:
            out[str(target)] = row["id"]
    return out


def demote_superseded(rows: list[dict], superseded_by: dict[str, str]) -> list[dict]:
    """Rank a superseded entry below every entry that is not superseded. In place.

    A correction is not a better MATCH, it is a more current one, so the score order inside each
    group is left exactly as it was — only the group changes. Nothing is dropped: a superseded
    entry is history the caller may still want, and hiding it is what pruning is for.
    """
    for row in rows:
        row["superseded_by"] = superseded_by.get(row["id"])
    rows.sort(key=lambda r: 1 if r.get("superseded_by") else 0)
    return rows


def _id_constraint(ids: list[str], *, exclude: bool) -> tuple[str, list[str]]:
    """`e.id NOT IN (...)` or `IN`, bound as parameters. Empty when there is nothing to bind.

    An empty `IN ()` is a SQLite syntax error. A vault with no supersedes must keep the query
    it had before the two-phase scan, placeholders and all.
    """
    if not ids:
        return "", []
    op = "NOT IN" if exclude else "IN"
    return f"e.id {op} ({','.join('?' * len(ids))})", list(ids)


def search(db: str | Path, query: str, kind: str | None = None, state: str | None = None,
           agent: str | None = None, project: str | None = None, limit: int = 10,
           since: str | None = None, until: str | None = None,
           include_pruned: bool = False) -> list[dict]:
    """Rank entries for `query`. AND first, then topped up from the OR ranking (#43).

    `pruned` entries are excluded unless the caller asks for them (`include_pruned`, or an explicit
    `state="pruned"`). Pruning is the vault's decision that an entry has no recall or training value —
    a session dump promoted to a note, a status paste, a duplicated handoff — and before this filter
    existed such an entry came back at rank 1 for a query that matched its own words, which taught
    agents to distrust recall. The graph and the exports keep reading pruned entries: pruning is about
    what retrieval offers, not about what history is allowed to remember.

    A superseded entry is not dropped, it is ranked below every current entry, and that preference
    happens before the cut. The first scan excludes superseded ids, so a crowd of stale matches
    cannot fill the candidate window and push the current answer past `limit`. Only when that scan
    is shorter than `limit` does one more scan fill the remaining slots from the superseded rows.
    Every row carries `superseded_by` (the id of the entry that corrects it, or None), and the
    score order inside each group is untouched. A claim that has been corrected used to rank beside
    its correction — and, once the stale matches outnumbered the window, instead of the current one.

    Every token is ANDed, which is precise and, for a question-shaped query, nearly empty: one word
    ("why", "did") in no note at all used to produce nothing, and the OR fallback that fixed that
    (#25) only ran on an EMPTY result. One rare token sitting in one unrelated note therefore
    satisfied the AND, the fallback never fired, and the caller got a one-row answer that looked
    complete. The AND ranking still comes first — a note matching every token beats a note sharing
    one — but when it is shorter than the caller asked for, the remaining slots are filled from the
    OR ranking, so the answer is somewhere in the list instead of absent from it.
    """
    c = connect(db)
    match, loose = _fts_query(query), _fts_query_or(query)
    if not match:
        c.close()
        return []
    where: list[str] = []
    params: list = []
    for col, val in (("kind", kind), ("state", state), ("agent", agent), ("project", project)):
        if val:
            where.append(f"e.{col} = ?")
            params.append(val)
    if not state and not include_pruned:
        where.append("e.state != 'pruned'")
    for value, is_upper in ((since, False), (until, True)):
        if value:
            op, instant = time_bound(str(value), upper=is_upper)
            where.append(f"e.created {op} ?")
            params.append(instant)
    window = max(limit * CANDIDATE_WINDOW, limit)
    try:
        superseded_by = superseded_by_map(c)
        superseded_ids = list(superseded_by)
        # Current rows first. Excluding the superseded ids here, rather than demoting after the
        # LIMIT, is what makes the preference global: the window is spent on current matches.
        exclude, exclude_params = _id_constraint(superseded_ids, exclude=True)
        current_where = where + ([exclude] if exclude else [])
        current_params = params + exclude_params
        rows = _scan(c, match, current_where, current_params, window)
        if loose and loose != match and len(rows) < limit:
            seen = {r["id"] for r in rows}
            rows += [r for r in _scan(c, loose, current_where, current_params, window)
                     if r["id"] not in seen]
        rows.sort(key=lambda r: r["score"])
        if len(rows) < limit and superseded_ids:
            # One extra scan, not a second AND-then-OR. The looser expression still returns an
            # AND hit, and an OR-only superseded hit is demoted rather than dropped.
            include, include_params = _id_constraint(superseded_ids, exclude=False)
            fill_match = loose if loose and loose != match else match
            seen = {r["id"] for r in rows}
            fill = [r for r in _scan(c, fill_match, where + [include], params + include_params,
                                     limit - len(rows)) if r["id"] not in seen]
            fill.sort(key=lambda r: r["score"])
            rows.extend(fill)
    finally:
        c.close()
    return demote_superseded(rows, superseded_by)[:limit]


def rows_by_ids(db: str | Path, ids: list[str]) -> list[dict]:
    """Load entry rows in `ids` order. No FTS, no score. Missing ids are skipped."""
    wanted = [i for i in ids if i]
    if not wanted:
        return []
    c = connect(db)
    try:
        marks = ",".join("?" * len(wanted))
        found = {r["id"]: dict(r) for r in c.execute(
            f"SELECT * FROM entries WHERE id IN ({marks})", wanted
        ).fetchall()}
    finally:
        c.close()
    out = []
    for i in wanted:
        row = found.get(i)
        if row is None:
            continue
        row.setdefault("snip", "")
        row.setdefault("score", 0.0)
        out.append(row)
    return out


def stats(db: str | Path) -> dict:
    c = connect(db)
    total = c.execute("SELECT count(*) FROM entries").fetchone()[0]
    by_state = {r[0]: r[1] for r in c.execute("SELECT state, count(*) FROM entries GROUP BY state")}
    by_kind = {
        r[0]: r[1]
        for r in c.execute("SELECT kind, count(*) FROM entries GROUP BY kind ORDER BY 2 DESC")
    }
    ents = c.execute("SELECT count(*) FROM entities").fetchone()[0]
    edges = c.execute("SELECT count(*) FROM edges").fetchone()[0]
    live = c.execute("SELECT count(*) FROM edges WHERE valid_to IS NULL").fetchone()[0]
    c.close()
    return {"entries": total, "by_state": by_state, "by_kind": by_kind,
            "entities": ents, "edges": edges, "edges_live": live, "edges_closed": edges - live}
