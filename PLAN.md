# Plan

This file is the live backlog. Unchecked boxes in older copies of this document
were recitations — MCP, the Hermes provider, capture, hybrid search, and the
three exports already shipped on `main` (v0.11.1). Do not rebuild them.

Priorities are "what unblocks Dirk today", not what is most fun to build.
Design constraints and steal/leave tables live in [docs/DESIGN.md](docs/DESIGN.md).

## Shipped (do not reopen)

- Markdown vault as source of truth; disposable FTS5 index; temporal graph with
  closed predicates and validity windows
- Promotion gate (importance + evidence); `raw | promoted | pruned` as training labels
- `sigil export` SFT / DPO / graph, with `--evidence-kind` and `--min-evidence-bytes`
- MCP (`search`, `write`, `timeline`, `neighbors`, `stats`)
- Hermes `MemoryProvider` (`memory.provider: sigil`) — prefetch, no per-turn entries
- `sigil-capture` timer, chunk salvage, `sigil embed` + hybrid search
- `sigil brief` (standing answers, derived, under `.sigil/brief/`)
- Entity hubs at `entities/<slug>.md`
- Deterministic wiki compile (`sigil wiki build` → `wiki/`)
- Wiki lint (`sigil wiki lint`: dangling, orphans, live forks, stale sources)
- Honest SFT card (`export sft` drops claim-only by default; `<stem>.card.json`)
- Graph-depth search (`search --graph-depth 1` appends neighbor notes)
- Entity hubs prune stale files; never-edged nodes get no hub

## Next

Ordered. Wiki is a **compile**, not a second store: deleting `wiki/` and rebuilding
must lose nothing that is not already in `notes/` + live edges.

- [x] **M-wiki-0 — deterministic compile** (`#35`). `sigil wiki build` writes
  `wiki/index.md` plus one page per entity with ≥ `--min-live` live incident edges
  (default 2). Graph = live edges; claims = promoted summaries of carrier notes.
  Byte-identical rebuild. Default search still indexes only `notes/`.
- [x] **M-wiki-1 — lint.** Dangling refs, orphan hubs, two live edges that share
  src+predicate+different dst, wiki page citing a superseded or pruned id. No LLM.
  Contradiction is date arithmetic (Graphiti steal).
- [ ] **M-wiki-2 — optional LLM concept articles.** Isolated vault first. A concept
  page still cites entry ids; `wiki --check` fails if a source is gone.
- [x] **M-sft-0 — honest dataset card.** Counts, hashes, builder version,
  evidence_kind histogram, ask-filter drop count. Default SFT excludes claim-only
  unless `--include-claim`.
- [ ] **M-sft-1 — first local LoRA.** Eval = live-vault gold questions without
  retrieval. If weights lose to `sigil search` in context, stop.
- [x] **M-graph-query.** `search --graph-depth 1` pulls neighbors of matched
  entities so a correction surfaces when the words differ.

## Non-goals

- A hosted service, a dashboard, a vector DB of our own, or an agent framework
- Replacing sigil with mem0, Honcho, Hindsight, or `hwiki` — those are recall
  engines and none of them export labelled SFT/DPO
- Theory-of-mind representations (Honcho's dialectic)
- Summarising everything. The raw layer stays raw and cheap
- Obsidian as a dependency (it is an optional viewer of the markdown)
