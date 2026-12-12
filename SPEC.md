# Agent Brain — Technical Specification for Any Personal AI Assistant

Version 1.0 · written for a single personal AI assistant (optional 2–4 helper bots) · pure Python 3 standard library + SQLite FTS5 + plain JSONL/Markdown files.

This spec is written to be handed directly to an AI assistant (Grok Bot, Claude, ChatGPT, Cursor, Codex, or any agent with a shell and a persistent folder). It describes a persistent memory ("the brain") that lives in files on the bot's box, a deterministic trigger-recall engine that costs **zero model calls** to run, and an operating discipline that keeps every turn small. Every rule in here comes from a design that has run in production for months; the "Why" notes record the failures that forced each rule.

> **Reference implementation.** This repository ships a working, tested implementation of this spec in
> [agent_brain/](agent_brain/) (pure Python standard library + SQLite FTS5). Differences from the text below:
> the default root is `$BRAIN_DIR` or `~/agent-brain` (on Grok Bot use `BRAIN_DIR=/workspace/brain`); tests use
> `pytest`; harvest steps H1–H5 and normalisation are done by the assistant and imported with
> `brain harvest apply <file.jsonl>`; the optional multi-bot protocol (section 11) is not implemented yet.
> Section 15 (standing rules, preflight and the zero-LLM fleet check) is implemented.
> Paths like `/workspace/brain` are examples for a Grok Bot box; any persistent folder works.

---

## 0. Quick-Start Prompt for Your Assistant

Paste this into chat together with this file:

```text
I'm giving you a technical spec called "Agent Brain". Please build it for me on your box, exactly as written:

1. Read the whole spec first. Work only under /workspace/brain (never in folders named build, dist, out, target, coverage, or any dot-folder like .cache).
2. Build it in the phases in section 14, and run each phase's acceptance tests before moving on. Show me a one-line result per phase.
3. In Phase 0, harvest everything you already know about me (your memory, our past conversations, files on your box, my routines) into the brain as small dated facts. Show me the list of people, places and topics you found so I can correct names and nicknames.
4. Train and test the trigger recall until it finds the right fact at least 95% of the time within 250 tokens. Report the score.
5. When it passes, propose the standing-instructions block from section 9 for your profile and ask me before applying it.
6. Don't spend money, send messages, or delete anything outside /workspace/brain without asking me first.
Keep your updates to me short (3–5 lines). Put long reports in /workspace/brain/scratch/ and give me the path.
```

---

## 1. Goals, Non-Goals and Design Principles

### 1.1 Goals
1. **Never forget what the owner told you.** Preferences, people, dates, decisions, recurring chores and corrections survive across chats, restarts and box replacements.
2. **Recall the right few facts on every turn automatically**, without the owner having to say "remember…".
3. **Cut usage.** One small tool call per turn replaces 5–8 exploratory calls (memory search, transcript search, file reads, re-asking the owner). Recall output is hard-capped at **≤ 250 tokens**.
4. **Be auditable.** Every fact has an ID; every answer that relied on memory cites the IDs it used.
5. **Be boring to run.** No servers, no paid APIs, no embeddings, no ML libraries, no daemons. If the box is wiped, a restore from backup is one command.

### 1.2 Non-Goals
- Not a document store for big files (store a pointer and a 1-line summary instead).
- Not a password manager. Secrets never go into the brain (see §4.7).
- Not a semantic/vector search system. Aliases plus BM25 plus a trained trigger map outperform naive embeddings for a single person's memory and cost nothing.

### 1.3 Principles (each one paid for by a real failure)
| # | Principle | Why (the failure it prevents) |
|---|---|---|
| P1 | **Files are the source of truth; the database is derived and rebuildable.** | A corrupted or stale index must never lose a memory. `brain reindex` rebuilds everything from JSONL. |
| P2 | **Append-only, latest-row-wins.** Edits and deletions are new rows, never in-place rewrites. | In-place edits lost history and made "why did you think that?" unanswerable. |
| P3 | **One call at the start of every turn.** | Measured: when the start-of-turn call was optional, only 23% of turns ran it, and the bot re-recommended something the owner had already rejected. Make it mandatory in the profile and audit coverage weekly. |
| P4 | **Hard output caps, cut — never spill.** | Recall blocks that "just added one more fact" grew to 3,000–10,000 tokens per turn within weeks. Caps are enforced in code, not in prose. |
| P5 | **Broad tags never become triggers.** | Tagging facts with generic words ("home", "misc", "routine", "decision") made them fire on almost every message. A stop-list of broad tags is mandatory. |
| P6 | **Owner decisions and corrections get a reserved lane.** | A decision saved minutes earlier lost the ranking contest to older, wordier facts. The owner's recent directives get their own ≤ 80-token lane that is packed first. |
| P7 | **Nothing prints "REMEMBERED" until it is read back from disk.** | A write once went to a temporary copy (a leaked environment variable pointed at a test folder) and was lost while the bot told the owner it was saved. |
| P8 | **Tests never touch live data, and test leftovers are cleaned up.** | Test rows leaked into live logs and skewed health stats; a test suite that copied the whole brain per test wrote ~25 GB per run and filled the disk to 100%. |
| P9 | **Supersede, don't duplicate.** | Near-duplicate facts with different values ("oil change every 5,000 mi" vs "every 7,500 mi") both surfaced and the bot picked the wrong one. |
| P10 | **Measure, don't assume.** | "It should be saving usage" was false until measured. Every claim in §10 has a metric and a command that prints it. |
| P11 | **Every feature has an off switch and a rollback.** | When a change misbehaves at 11 PM, an env flag (`BRAIN_NO_<FEATURE>=1`) restores the old behaviour instantly without code surgery. |
| P12 | **Rejected ideas stay rejected.** | Without a "tried and rejected" registry the bot cheerfully re-proposed things the owner had already said no to. |

---

## 2. Platform Constraints (assistant sandbox or "box")

- Location: **`/workspace/brain/`** only. The box is persistent but may be replaced by a fresh one during updates; anything inside folders named **`build`, `dist`, `out`, `coverage`, `target`**, any **dot-prefixed cache folder** (`.cache`, `.next`, etc.), `/workspace/browser-cdp` or `/workspace/screenshots` can be lost. Never use those names for anything durable. Backups go to `/workspace/brain-backups/` (and optionally the owner's cloud drive).
- Runtime: system `python3` (3.10+), modules used: `sqlite3 json re os pathlib datetime hashlib fcntl argparse tarfile shutil difflib statistics time math unicodedata`. Verify FTS5 at init: `sqlite3.connect(':memory:').execute("create virtual table t using fts5(x)")` must succeed.
- No pip installs, no virtualenv, no network calls from brain code.
- Box clock is in the owner's time zone; store timestamps as ISO-8601 **with offset** (`2026-12-12T08:30:00-08:00`) and display in the owner's zone.
- Other bots may share the box: use file locks on every append (§4.5).
- Disk and inode limits are real. The brain must stay small (target < 50 MB for years of facts) and its own tests must clean up (§12.4).

---

## 3. Architecture and Directory Tree

```text
/workspace/brain/
├── brain                    # tiny launcher:  #!/bin/sh  exec python3 /workspace/brain/brain.py "$@"
├── brain.py                 # CLI entry point (argparse, lazy imports, < 150 ms cold start)
├── lib/
│   ├── store.py             # JSONL append (locked), latest-row-wins loader, atomic JSON write
│   ├── index.py             # SQLite/FTS5 derived index build + incremental update
│   ├── recall.py            # Tier 1–3 recall engine + token packer
│   ├── triggers.py          # trigger map load/match, alias normalisation
│   ├── train.py             # entity mining, alias proposals, eval-set generation, weight tuning
│   ├── harvest.py           # Phase 0 normaliser: raw notes -> atomic facts, dedupe, conflicts
│   ├── guards.py            # secret scan, broad-tag stop-list, size limits
│   └── doctor.py            # health checks, disk/inode guard, backup/restore
├── data/                    # SOURCE OF TRUTH (back this up)
│   ├── facts.jsonl          # every fact row (append-only, latest row per id wins)
│   ├── events.jsonl         # turn/recall/cite/miss telemetry (ids only, never fact text)
│   ├── triggers.json        # curated entity & alias trigger map (atomic rewrite, versioned)
│   ├── guards.md            # Tier 1 standing guards (≤ 40 tokens rendered)
│   ├── profile.md           # compact owner profile snippet (≤ 120 tokens)
│   ├── rejected.jsonl       # tried-and-rejected registry
│   └── drafts.jsonl         # index of deliverable files (dr- ids)
├── derived/                 # REBUILDABLE (safe to delete; brain reindex recreates)
│   ├── brain.db             # SQLite: facts table + FTS5 + trigger table + stats
│   └── retention.json       # use counts / last-used cache
├── eval/
│   ├── recall_cases.jsonl   # synthetic + real-miss evaluation prompts with expected ids
│   └── results/             # one JSON per test-recall run (keep last 20)
├── harvest/                 # Phase 0 raw extracts and review sheets (kept for audit)
├── scratch/                 # long outputs, reports, drafts (chat gets a path, not the text)
├── archive/                 # compaction output (older event logs gzipped)
└── tests/                   # unit tests (stdlib unittest), run against a temp BRAIN_DIR
/workspace/brain-backups/    # dated tar.gz backups + restore script
```

### 3.1 Data flow
```text
owner message ──► brain turn "<msg>" --tid <turn id>
                    │ 1. log the ask (events.jsonl)
                    │ 2. Tier 1 guards (always)            ≤ 40 tok
                    │ 3. due/overdue slice                 ≤ 40 tok
                    │ 4. Tier 2 trigger match (aliases → fact ids)
                    │ 5. Tier 3 FTS5 BM25 + weights → greedy pack ≤ 250 tok
                    │ 6. rejected-registry hits (outside the cap, never cut)
                    ▼
               ≤ 300-token block printed to the bot
bot answers ──► cites [Cited: nt-…] ──► brain remember / supersede for anything new
```

### 3.2 Why both a trigger map **and** FTS5
- FTS5/BM25 finds facts that share words with the message. It fails on nicknames ("Bobby" vs "Robert"), relationships ("my sister"), vague references ("the truck thing") and possessives.
- The trigger map closes exactly those gaps, deterministically, and it is **trained on the owner's own data** (§7). Together they reach ≥ 95% Recall@5 on realistic prompts with no model calls.

---

## 4. Data Model and Fact Lifecycle

### 4.1 Fact row (one JSON object per line in `data/facts.jsonl`)
```json
{"id":"nt-3f9a1c","v":1,"type":"preference","priority":2,
 "created":"2026-12-12T08:30:00-08:00","updated":"2026-12-12T08:30:00-08:00",
 "tags":["car","maintenance"],"entities":["car:blue-pickup"],
 "summary":"Blue pickup: oil change every 7,500 miles at the dealer on Main St; last done 2026-11-02 at 48,200 mi.",
 "body_path":null,"source":"chat:t123u","agent":"main",
 "supersedes":"nt-77b210","status":"active","due":null,"expires":null,"pinned":false}
```

| Field | Rules |
|---|---|
| `id` | `nt-` + 6 hex of `sha1(summary + created)`. Drafts use `dr-`. On collision, re-hash with a counter. Never reuse an id. |
| `v` | Row version, increments on every update row for the same id. |
| `type` | One of: `person` `preference` `rule` (owner's standing instruction) `decision` `event` (dated happening) `commitment` (something someone must do, has `due`) `routine` `place` `thing` (car, appliance, account — never credentials) `project` `note`. |
| `priority` | 1 = always relevant when matched (rules, health/safety, hard dislikes), 2 = normal, 3 = trivia. |
| `tags` | 1–4 lowercase narrow tags. Broad tags (§4.6) are refused. |
| `entities` | Canonical keys like `person:maria`, `place:lake-cabin`, `thing:blue-pickup`, `project:garden-shed`. These link to the trigger map. |
| `summary` | **≤ 200 characters**, key information first, self-contained (names, numbers, dates). This is what recall shows. |
| `body_path` | Optional path to a Markdown file in `scratch/` or `data/bodies/` for long detail; shown only by `brain expand`. |
| `source` | Where it came from: `chat:<turn id>`, `memory`, `transcript:<date>`, `file:<path>`, `routine:<name>`. |
| `status` | `active` · `superseded` · `forgotten` · `done` (commitments) · `expired`. |
| `supersedes` | Id of the fact this replaces (set by `brain supersede`). |
| `due` / `expires` | ISO dates. `due` feeds `brain due`; `expires` auto-moves the fact to `expired` during compaction. |
| `pinned` | Pinned facts never decay in ranking (rules, allergies, medical, standing preferences). |

### 4.2 Lifecycle
```text
remember ─► active ──supersede──► superseded (new fact links back via "supersedes")
              │
              ├─forget──► forgotten   (hidden from recall; row kept for audit)
              ├─done────► done        (commitments)
              └─expires─► expired     (by compaction)
```
- **Latest row per id wins.** Loading = read every line, keep the last row seen for each `id`.
- **Never rewrite `facts.jsonl` in place** except `brain forget --purge` (owner's explicit privacy request only), which rewrites atomically and logs an `events.jsonl` row with the id only.

### 4.3 The write contract (`brain remember`)
1. Validate: summary present and ≤ 200 chars (or the bot must split it / move detail to a body file); 1–4 tags, none broad; type valid.
2. **Secret scan** (§4.7) → refuse with `FAILED: looks like a secret`.
3. **Duplicate check** against active facts: exact (normalised text hash) → `DUPLICATE nt-xxxxxx`, nothing written. Near-duplicate (token-set Jaccard ≥ 0.80, or `difflib` ratio ≥ 0.85) → refuse unless `--force`.
4. **Conflict check**: same entity + same attribute words but different numbers/dates (e.g. both mention `person:maria` + "birthday") → refuse with `CONFLICT nt-xxxxxx: use brain supersede nt-xxxxxx "<new text>"`.
5. Append under lock (§4.5), then **read the row back from the resolved file path**, confirm it parses and equals what was written, update the index row, and confirm a `brain q` for the fact's top entity returns it.
6. Only then print: `REMEMBERED nt-3f9a1c -> /workspace/brain/data/facts.jsonl (entity car:blue-pickup)`.
7. Any failure: exit code 2 and `FAILED: <reason>` on stderr. **The bot must never tell the owner "saved" without seeing `REMEMBERED <id>`.**
8. Refuse writes when `BRAIN_TEST=1` and the resolved data path is the live one (P8).

### 4.4 Supersede and forget
- `brain supersede nt-77b210 "new summary" [--tags …]` → writes the new fact with `supersedes`, then an update row for the old id with `status: superseded`. Recall hides superseded facts unless `--history`. Rule: **newer statement from the owner always wins**; if dates are unknown, the one with the later source timestamp wins and the conflict is listed in the harvest review sheet.
- `brain forget nt-xxxxxx --why "owner asked"` → update row `status: forgotten`. Recall and `q` never show it; `expand` shows it with a FORGOTTEN banner.
- `brain forget nt-xxxxxx --purge --why "..."` → physically removes all rows of that id (privacy); requires the owner's explicit words in `--why`.

### 4.5 Atomicity and concurrency (stdlib only)
```python
import fcntl, json, os
def locked_append(path, obj):
    line = (json.dumps(obj, ensure_ascii=False, separators=(',', ':')) + '\n').encode()
    assert b'\n' not in line[:-1]
    with open(str(path) + '.lock', 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
            try: os.write(fd, line)          # ONE write() per row: never torn
            finally: os.close(fd)
        finally: fcntl.flock(lk, fcntl.LOCK_UN)

def atomic_write_json(path, data):           # for triggers.json, retention.json, etc.
    tmp = f'{path}.tmp.{os.getpid()}'
    with open(tmp, 'w') as f: json.dump(data, f, indent=1); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)                    # atomic on the same filesystem
```
- Self-test: 50 parallel processes each append a 3 KB row → exactly 50 parseable rows, 0 torn lines.
- Loaders skip (and `doctor` reports) any unparseable line instead of crashing.
- SQLite: open with `timeout=5`, `PRAGMA journal_mode=WAL`, one writer at a time.

### 4.6 Broad-tag stop-list (mandatory)
Refuse these as tags (they make facts fire on everything): `misc, general, note, notes, info, stuff, home, life, personal, family, routine, decision, todo, important, update, chat, other, owner, me, bot`. Use narrow tags instead (`lawn`, `furnace`, `grandkids`, `medicare`, `fishing`). Families/people are expressed via **entities**, not tags.

### 4.7 Secret scan (refuse to store)
Regexes plus checks: 13–19 digit numbers passing Luhn (cards); `\b\d{3}-\d{2}-\d{4}\b` (SSN pattern); `(?i)(password|passcode|pin|security answer)\s*[:=]`; long base64/hex tokens (≥ 32 chars, mixed); bank routing + account pairs. Store "card ending 4421 is on autopay for electric" — never full numbers. Point the owner to the app's vault for credentials.

### 4.8 Other record types (same file conventions)
- **Commitments**: facts with `type: commitment` + `due` + `owner` ("bot" or "owner"). `brain done <id> --evidence "<what proves it>"` closes them. Re-dating requires `--why`.
- **Asks**: every turn logged by `brain turn --tid` is an ask; `brain asks --open` lists owner requests with no recorded delivery (evidence = a fact/draft naming the turn id, or `brain deliver <tid> --evidence …`).
- **Rejected registry** (`data/rejected.jsonl`): `{"id":"rj-…","what":"switching to brand-X lawn service","why":"owner said too pricey","date":"…","keywords":["brand-x","lawn service"]}`. Any keyword hit in a turn prints `REJECTED BEFORE: rj-… (why)` outside the recall cap.
- **Drafts**: `brain draft <topic> <file>` indexes a deliverable (letters, plans, lists) with a `dr-` id and a one-line summary so it is recallable later.

---

## 5. Trigger-Recall Engine

### 5.1 Output contract of `brain turn`
```text
TURN ir-91c2e0 tid=t123u clauses=2 logged
GUARDS: no purchases/sends/deletes without OK · plain short answers · times in Pacific · never store passwords
DUE: nt-a11b02 TODAY renew car registration (DMV online) · nt-0c4e77 OVERDUE 2d furnace filter
RECALL:
[nt-3f9a1c] Blue pickup: oil change every 7,500 miles at the dealer on Main St; last done 2026-11-02 at 48,200 mi.
[nt-5d20e4] Prefers Saturday-morning appointments; avoid Mondays (owner, 2026-10-03).
[nt-91aa07] Tire rotation due with next oil change; dealer coupon book is in the glovebox.
(3 facts, 96 tok; more: brain q "pickup" · brain expand <id>)
REJECTED BEFORE: rj-02 quick-lube chain on 5th St — owner: "they overfilled it last time"
```
- Total output **≤ 300 tokens** (token estimate = `len(text) // 4`). Guards ≤ 40, DUE ≤ 40, RECALL ≤ 250 and never more than what is left. Over-cap text is **cut, never spilled**. The REJECTED block is appended after the cap and never cut (it is tiny and prevents the costliest mistake).
- If nothing matches: `RECALL: no matching facts` (the bot then answers normally; it does **not** go searching transcripts unless the owner refers to something past — see §9).

### 5.2 Tier 1 — Always-On Standing Guards (≤ 40 tokens)
- Source: `data/guards.md`, maximum 6 bullets, each ≤ 12 words. Rendered as one line.
- Content: hard rules only (money, sending, deleting, health/safety, tone). Everything else is a normal fact with `priority: 1`.
- `brain doctor` fails if the rendered guards exceed 40 tokens.

### 5.3 Tier 2 — Entity and Alias Trigger Map
`data/triggers.json` (curated, versioned; mirrored into the `triggers` table in `brain.db`):
```json
{"version": 7, "updated": "2026-12-12T08:40:00-08:00",
 "entities": {
   "person:maria": {"label":"Maria (daughter)","aliases":["maria","mari","my daughter","our daughter","the kids' mom"],
                    "facts":["nt-1a2b3c","nt-44e0aa"],"boost":1.0},
   "thing:blue-pickup": {"label":"Blue pickup truck","aliases":["truck","pickup","the f-150","my truck","the blue truck"],
                    "facts":["nt-3f9a1c","nt-91aa07"],"boost":1.0},
   "place:lake-cabin": {"label":"Lake cabin","aliases":["cabin","the lake place","up north"],"facts":["nt-77c901"],"boost":0.8}},
 "topics": {"birthday":["birthday","bday","turning","party"], "doctor":["doctor","dr.","appointment","checkup"]},
 "stopwords": ["thing","stuff","that","again","please","remind","know","tell"],
 "weights": {"alias":3.0,"bm25":1.0,"coverage":0.5,"tag":0.3,"recency":0.2,"priority":0.3,"retention":0.15,"owner_lane_tokens":80,"floor_ratio":0.6}}
```
Matching (pure Python, deterministic):
1. Normalise the message: lowercase, Unicode NFKD fold, strip punctuation except `'` and `-`, collapse spaces; also produce a de-possessive form ("maria's" → "maria") and singular forms (strip a trailing "s" for words > 3 chars).
2. Match aliases **longest first** on word boundaries (phrases like "my daughter" before "daughter"). Each match yields its entity's fact ids with the entity boost.
3. Topic words expand the FTS query (e.g. "bday" adds "birthday") and give the topic's tag a match bonus.
4. Ambiguous aliases (shared by two entities, e.g. "the cabin" for two cabins) fire both at half boost and print a one-line disambiguation hint only if both make the pack.

### 5.4 Tier 3 — Hybrid Lexical + Trigger Scorer
For each candidate fact (union of Tier 2 hits and the top 40 FTS5 hits for the message; for multi-clause messages, also each clause, max 6 queries):

```text
score = W.alias     * alias_hit          (0, 0.5 or 1 × entity boost)
      + W.bm25      * bm25_norm          (FTS5 bm25() rank, negated and min-max normalised to 0..1)
      + W.coverage  * idf_coverage       (share of the query's IDF mass the fact's words cover)
      + W.tag       * tag_match          (1 if any fact tag equals a query word / topic)
      + W.recency   * exp(-age_days/180)
      + W.priority  * {1:1.0, 2:0.5, 3:0.0}[priority]
      + W.retention * retention          (use-weighted, §12.2; pinned = 1.0)
```
- Exclude `superseded / forgotten / expired / done` unless `--history`.
- **Noise floor**: after the first 3 candidates, drop anything below `floor_ratio` (0.6) × the top score — keeps output short when one fact clearly answers.
- **Two-lane greedy packing**:
  - Lane A (≤ `owner_lane_tokens` = 80): facts of type `rule/decision/preference` created from the owner's own words in the last 30 days that matched at all. Packed first.
  - Lane B: everything else by score, until the 250-token recall budget (or what is left of the 300 total) is used. A line that doesn't fit is skipped, and the packer tries the next smaller line (knapsack-greedy), so one long fact can't block three short relevant ones.
- Each line = `[id] summary` trimmed to 170 characters. The full fact is one `brain expand <id>` away (**lazy expand**).
- FTS5 table: `create virtual table facts_fts using fts5(summary, tags, entities, aliases, content='facts', content_rowid='rowid', tokenize='porter unicode61')`. The `aliases` column is filled from the trigger map so FTS also benefits from training. Query = OR of non-stopword terms (quoted), plus number-unit splits (`7,500mi` → `7500 OR mi`).
- Episodic fallback: if fewer than 2 facts pack **and** the message contains a past-reference cue ("last time", "I told you", "remember when", "we talked about"), print one hint line: `HINT: no fact found — search transcripts for "<key words>", then brain remember the answer.`

### 5.5 Latency budget
Cold start < 150 ms p95 on the box for `brain turn` with ≤ 20,000 facts: lazy-import only `sqlite3/json/re/os` in the hot path; open `brain.db` read-only (`file:…?mode=ro` URI); load `triggers.json` (cache a pickled alias automaton in `derived/` keyed by the file's mtime). No full JSONL scan per turn — the index is updated incrementally by `remember/supersede/forget`, and `doctor` detects drift (index row count ≠ active fact count → `brain reindex`).

---

## 6. Phase 0 — Knowledge Harvest and Bootstrap

Goal: turn everything the bot already knows about the owner into atomic, dated, tagged facts — before the owner has to repeat anything.

### 6.1 Sources, in order
| Step | Source | How (assistant tools; names vary by platform) | Output file |
|---|---|---|---|
| H1 | Built-in memory: the memory context shown at the top of every chat + stored memories | Copy the visible memory list verbatim; then call `RecallMemory` (SDK: `memory.recallMemory`) with no query and with topic queries: family, birthdays, health, doctor, medication, car, house, repairs, bills, insurance, travel, hobbies, food, church/community, friends, pets, routines, dislikes, schedule, phone, computer. Open any library paths it lists (people/places/workstreams). | `harvest/h1_memory.jsonl` |
| H2 | Past conversations | `SearchTranscripts` with the same topic list plus "remember", "don't", "always", "never", "I prefer", "my", "every", "birthday", "appointment"; then `ReadTranscript` around each hit (±3 messages) to capture the owner's exact words and date. Cap at ~150 hits in the first pass; prioritise the last 90 days, then older. | `harvest/h2_transcripts.jsonl` |
| H3 | Files on the box | List `/workspace` (depth 3, skip `node_modules`, dot-folders, binaries > 1 MB). Read notes, lists, Markdown, CSVs the bot made for the owner (shopping lists, trip plans, contact sheets, maintenance logs). | `harvest/h3_files.jsonl` |
| H4 | Routines, reminders and profile | List the bot's active routines/scheduled tasks and its profile/standing instructions. Each routine becomes a `type: routine` fact ("Every Monday 8 AM: weekly bill check"); each standing instruction becomes a `rule` or Tier 1 guard. | `harvest/h4_routines.jsonl` |
| H5 | Connected apps (optional, read-only) | If calendar/email connectors exist: recurring calendar events (birthdays, appointments), and senders the owner always keeps. Read only; never act. | `harvest/h5_apps.jsonl` |

Raw harvest row: `{"src":"transcript:2026-09-14","quote":"<owner's exact words>","date":"2026-09-14","hint":"car"}`.

### 6.2 Normalisation (`brain harvest normalize`)
The bot (LLM) does this **once**, in batches of ~40 raw rows, producing candidate facts; the script then validates, dedupes and resolves conflicts:
1. **Atomic**: one fact = one claim. "Maria's birthday is May 3 and she likes lilies" → two facts.
2. **Self-contained summary ≤ 200 chars**, key info first, with a date when known: "Maria (daughter) birthday May 3; likes lilies, not roses (said 2026-09-14)."
3. **Type, priority, 1–4 narrow tags, entities** (canonical keys, lowercase-hyphen).
4. **Dated**: `created` = date the owner said it (from the transcript/memory date), not today.
5. **Dedupe**: exact hash and near-dup (Jaccard ≥ 0.8) → keep the newest, list the others as merged.
6. **Conflict resolution**: same entity + attribute with different values → newer statement supersedes older (older stored with `status: superseded` so history survives). Undated conflicts go to the review sheet, not into recall.
7. **Exclusions**: secrets (§4.7), one-off chit-chat, anything the owner asked to forget, other people's private details that aren't useful for helping the owner.
8. Write via the same code path as `brain remember` (validation + read-back); print a tally: `HARVEST: 412 raw -> 236 facts (61 merged dupes, 9 superseded, 7 conflicts for review, 3 secrets refused)`.

### 6.3 Review sheet for the owner
`scratch/harvest-review-<date>.md`: (a) the entity list (people with relationship, places, things, projects) with proposed nicknames, (b) the 7–15 unresolved conflicts as yes/no questions, (c) the proposed Tier 1 guards. The owner answers in one short reply; the bot applies the answers with `supersede` / `forget` / trigger edits. **Ask only about what the data can't settle.**

### 6.4 Bootstrap the profile snippet
`data/profile.md` ≤ 120 tokens: name the owner prefers, time zone, household members, how they like answers (length, tone), and their top 3 standing preferences. This is **not** printed every turn (it belongs in the bot's profile once); `brain turn --profile` prints it for a new helper bot.

---

## 7. Trigger Training and Self-Test Loop

### 7.1 `brain train-triggers` — build the map from the owner's own facts
Deterministic mining (no model calls):
1. **Entities** from the `entities` field of every active fact (primary source).
2. **Names**: capitalised tokens/bigrams in summaries not at sentence start and not in a common-English wordlist (ship a small one inside the code; don't rely on `/usr/share/dict` existing — it was missing on a box and broke a check).
3. **Relationship phrases**: regex on "(my|our|his|her) (wife|husband|son|daughter|grandson|granddaughter|brother|sister|mom|dad|friend|neighbor|doctor|dentist|pastor|mechanic|vet|boss) <Name>?" → alias "my daughter" for the named entity.
4. **Nickname table** (built-in dict, ~150 common pairs, e.g. Robert→Bob/Rob/Bobby, William→Bill/Will/Billy, Elizabeth→Liz/Beth/Betty, Margaret→Maggie/Peggy, Katherine→Kate/Kathy, James→Jim/Jimmy, Richard→Rick/Dick, Michael→Mike, Patricia→Pat/Patty, Jennifer→Jen/Jenny, Thomas→Tom/Tommy, Charles→Chuck/Charlie). Add both directions.
5. **Things**: make/model/colour phrases ("blue F-150", "Kenmore fridge"), plus generic heads ("truck", "fridge", "furnace") when exactly one owned thing has that head noun.
6. **Places**: "the cabin", city names, "church", "the clinic" etc. tied to entities.
7. **Topic words**: for each tag, the 3–5 highest-IDF words co-occurring with it across facts.
8. **Collisions**: an alias pointing to > 1 entity is marked ambiguous (half boost); an alias that matches > 15% of all facts is demoted to a stopword (it's noise).

Output: `data/triggers.proposed.json` + a diff summary. The bot reviews (it may add obvious aliases it knows from conversation), then `brain train-triggers --apply` writes `triggers.json` atomically with `version+1` and keeps the previous version as `triggers.json.v<N>` (last 5).

### 7.2 `brain test-recall` — synthetic evaluation set from the owner's facts
Case generation (deterministic templates, then the bot adds ~20 hand-written realistic ones once):
| Kind | Template example | Expected |
|---|---|---|
| direct | "When is Maria's birthday?" | the birthday fact |
| alias | "What should I get Mari this year?" | birthday + gift-preference facts |
| relationship | "Remind me what my daughter likes" | Maria facts |
| vague | "Is the truck thing due soon?" | oil-change fact |
| possessive/plural | "the grandkids' school schedules" | each grandchild's school fact |
| multi-topic | "Book the dentist and check if the furnace filter is due" | dentist fact + filter fact (both in top 5) |
| temporal | "What did I decide about the roof last month?" | the roof decision |
| negative | "What's the weather tomorrow?" | **no** personal facts (precision test) |

Format (`eval/recall_cases.jsonl`): `{"q":"Is the truck thing due soon?","expect":["nt-3f9a1c"],"kind":"vague","split":"train"}`. 30–50 cases minimum, **≥ 30% held out** (`split: "holdout"`) and never used for tuning.

Metrics printed (and saved to `eval/results/<ts>.json`):
```text
TEST-RECALL v7 cases=48 (train 33 / holdout 15)
Recall@5   train 97.0%  holdout 96.7%   (target >= 95%)
MRR        0.91        precision@5 0.78   negative-case leak 0/4
tokens     mean 142  p95 231  max 248 (cap 250)  over-cap 0
latency    p50 41 ms  p95 88 ms (target < 150 ms)
misses: [vague] "the cabin stuff" -> expected nt-77c901, got [] (no alias "cabin stuff"; stopword 'stuff' ok)
RESULT PASS
```

### 7.3 Tuning loop
Repeat up to 5 rounds, holdout untouched:
1. For each training miss, classify the cause: **missing alias** (add the owner's phrasing), **stopword swallowed a key word** (remove from stopwords), **budget squeeze** (summary too long → rewrite to ≤ 160 chars with key info first), **wrong entity link** (fix `entities`), **noise outranking** (raise `alias` weight or lower `recency`).
2. Small grid search over weights (alias 2–4, bm25 0.5–1.5, floor 0.5–0.7) on the train split only; pick the best Recall@5, ties broken by fewer tokens.
3. Re-run. **Pass = holdout Recall@5 ≥ 95%, p95 tokens ≤ 250, p95 latency < 150 ms, 0 negative-case leaks.**
4. If holdout lags train by > 5 points, the map is overfitted: remove aliases added only for a single case and regenerate cases.

### 7.4 Continuous learning (the system keeps getting better on its own)
- **Owner correction** ("Remember I told you…", "No, I meant…", "You forgot…"): the bot finds or creates the right fact, then runs
  `brain miss "<owner's exact words>" --expected nt-xxxxxx` → adds the owner's phrasing as an alias of the fact's entity (or a new entity), appends the case to the eval set (alternating train/holdout), and prints `LEARNED alias "the lake place" -> place:lake-cabin (case #49)`.
- **Citation audit** (automatic): every `[Cited: …]` id that was **not** in that turn's recall output is logged as `cited_not_recalled`. Weekly `brain train-triggers --from-misses` turns these into alias proposals.
- **New facts** automatically extend the map for their `entities` at write time (no retrain needed for existing entities).
- Weekly `brain test-recall` in maintenance; a drop below 95% prints one line in the weekly report.

---

## 8. CLI Command Contract

All commands: `brain <cmd> …`; exit 0 on success, 2 on validation failure (`FAILED: …` on stderr), 3 on doctor failure. Global flags: `--agent <tag>` (default `main`; env `BRAIN_AGENT`), `--json` (machine output). Env `BRAIN_DIR` overrides the root (tests only; every write prints the resolved path).

| Command | Purpose | Key flags | Example output |
|---|---|---|---|
| `brain init` | Create tree, check FTS5, write empty files, install launcher at `~/.local/bin/brain` (symlink) | `--force` (never overwrites data/) | `INIT OK /workspace/brain (fts5 yes, python 3.11)` |
| `brain turn "<msg>" --tid <id>` | **The one start-of-turn call.** Logs the ask, prints guards + due + recall (≤ 300 tok) + rejected hits | `--deep` (cap 500, for messages with ≥ 4 separate asks), `--peek` (no logging), `--history` | see §5.1 |
| `brain remember "<summary>"` | Save one fact (contract §4.3) | `--type --tags --entities --priority --due --expires --body <file> --pin --force --source` | `REMEMBERED nt-3f9a1c -> …/facts.jsonl` |
| `brain q "<query>"` | Search facts (no logging of an ask) | `-k 8`, `--type`, `--tag`, `--entity`, `--history`, `--tokens 250` | ranked `[id] summary` lines |
| `brain expand <id>…` | Full fact + body + history chain (lazy detail) | `--history` | full JSON-ish view + supersede chain |
| `brain supersede <id> "<new>"` | Replace a fact keeping history | same as remember | `SUPERSEDED nt-77b210 -> REMEMBERED nt-3f9a1c` |
| `brain forget <id> --why "…"` | Hide from recall, keep audit | `--purge` (privacy rewrite) | `FORGOTTEN nt-…` |
| `brain done <id> --evidence "…"` | Close a commitment | `--note` | `DONE nt-…` |
| `brain due` | Overdue, today, next 7 days (≤ 8 lines) | `--days 7` | `nt-0c4e77 OVERDUE 2d furnace filter` |
| `brain asks --open` | Owner requests with no recorded delivery | `--days 14` | `t118u 2026-12-09 "find a plumber" (open 3d)` |
| `brain reject "<what>" --why "…"` | Add to the rejected registry | `--keywords a,b` | `REJECTED rj-04` |
| `brain draft <topic> <file>` | Index a deliverable file | `--summary --tags` | `DRAFTED dr-5a1c90 scratch/xmas-list.md` |
| `brain harvest <step>` | Phase 0: `collect` / `normalize` / `review` / `apply` | `--src h1..h5 --dry` | tallies (§6.2) |
| `brain train-triggers` | Mine/propose/apply the trigger map | `--apply --from-misses --dry` | `PROPOSED +38 aliases, 3 ambiguous, 2 demoted` |
| `brain test-recall` | Run the eval set | `--split holdout --tune --rounds 5` | see §7.2 |
| `brain miss "<words>" --expected <id>` | Learn from a missed recall | | `LEARNED alias …` |
| `brain compact` | Weekly maintenance (§12) | `--dry` | `COMPACT ok: 6 expired, 2 dup merged, events 4.1MB->0.3MB gz` |
| `brain molt` | Write a handoff snapshot when a chat gets long (§12.3) | `--turns 20` | `MOLT dr-… scratch/molt-2026-12-12.md (open asks 3, due 2)` |
| `brain doctor` | Health + disk/inode guard | `--fix` (safe fixes only: reindex, clean own temp) | `DOCTOR PASS 14/14` or failing lines |
| `brain backup` | Tar the source of truth | `--verify --restore <file> --to <dir>` | `BACKUP OK brain-backups/brain-20261212-0300.tgz 1.2MB sha256 …` |
| `brain reindex` | Rebuild `derived/` from files | `--full` | `REINDEX 236 facts, 412 aliases, 38 ms` |
| `brain stats` | Usage telemetry (§10.3) | `--days 7` | turn coverage, tokens, cites, misses |

Argument rules learned the hard way: accept the common verbs a bot will guess as aliases of `remember` (`note, save, add, record, write`) so a guessed command never silently runs something else; an unknown command prints the 5-line usage, never a stack trace.

---

## 9. Agent Profile / Standing Instructions Block

Apply via the bot's profile update (`UpdateProfile` or the app's agent settings) **after the owner approves**. Keep it short — profiles are read every turn.

```text
MEMORY ("the brain") — /workspace/brain is my long-term memory. Rules:
1. FIRST call of every turn where the owner wrote something: run
   brain turn "<owner's message, verbatim>" --tid <turn id>
   (add --deep only if the message has 4+ separate asks). Do not also run brain q, memory search or transcript search unless the turn output says nothing matched AND the owner refers to something from the past.
2. Use what it prints. If a guard applies, follow it. If REJECTED BEFORE appears, don't re-suggest that thing.
3. Need more detail on a recalled line? brain expand <id> — don't re-read whole files.
4. SAVE in the same turn, before replying, anything durable the owner says: a preference, decision, correction, new person/place/thing, date, appointment, promise you made. Use brain remember "<key info first, ≤200 chars>" --type … --tags … --entities …  If the owner changes something, use brain supersede <old id> "<new>". Never say "saved"/"I'll remember" until you see REMEMBERED <id>.
5. When the owner says you forgot or missed something: fix the fact, then brain miss "<the owner's exact words>" --expected <id>.
6. Every reply that relied on the brain ends with [Cited: id1, id2]. List every fact id that shaped the answer; omit none; invent none.
7. Keep chat replies short (≤ 5 lines). Long output goes to /workspace/brain/scratch/<date>-<topic>.md and the reply gives the path; register it with brain draft.
8. Never store passwords, full card/account numbers or ID numbers in the brain.
9. Never send, buy, delete, or post without the owner's OK.
```

---

## 10. Usage-Reduction Architecture (and how to prove it)

### 10.1 Where the savings come from
| Mechanism | Before | After |
|---|---|---|
| Single-call intake (`brain turn`) | 5–8 calls per turn: memory search, transcript search, file listing, file reads, follow-up question to the owner | 1 call, ≤ 300 tokens of output |
| Hard recall cap | Whole notes files or long memory dumps pasted into context (thousands of tokens) | ≤ 250 tokens, cut not spilled |
| Lazy `expand` | Full detail loaded "just in case" | Detail only for the 0–2 facts actually needed |
| Scratch offload | Long reports echoed into chat (they are re-read on every later turn) | ≤ 5-line reply + file path |
| Compact profile snippet | Long profile/instructions | ≤ 120-token snippet + the §9 block |
| Repeat suppression | Same recall printed again for follow-ups in the same topic | Second `turn` within 30 min on the same entities prints `unchanged since 08:42: nt-a, nt-b` (guards still print; new facts still show) |
| Fewer clarifying questions | Owner re-explains things | The fact is recalled; ask only when the data can't settle it |
| Script-only maintenance | A bot woken nightly to "tidy memory" | One weekly scheduled run that executes `brain compact && brain test-recall && brain doctor && brain backup` in a single shell call and messages the owner only on FAIL |

Reference measurement from the production design this spec is distilled from: with ~10,000 facts, the single start-of-turn call averaged **~245 tokens** over the last 50 turns (max 326 with the deep mode).

### 10.2 Honesty rule
Fewer tokens per lookup **is not the same as a lower bill**. Claim usage savings to the owner only after comparing the app's own usage/plan page (or the subscription-usage tool) for two comparable weeks before and after. Until then say "fewer tool calls and smaller context per turn", not "saves X%".

### 10.3 Telemetry (ids and numbers only, never fact text)
`events.jsonl` rows: `{"ts":…,"ev":"turn","tid":"t123u","agent":"main","tok":142,"recall_ids":[…],"ms":41}`, `cite`, `expand`, `miss`, `remember`. `brain stats` prints: turn coverage % (turns with a `turn` call ÷ owner turns seen — target ≥ 95%), mean/p95 turn tokens, cites per turn, `cited_not_recalled` rate, misses learned, expands per turn.

---

## 11. Optional Multi-Bot Pointer Protocol (2–4 bots)

Only if the owner adds helper bots (for example a "Household" bot and a "Travel" bot) on the same box.
- **One shared brain** at `/workspace/brain`; every write carries `--agent <tag>` (registered in `data/agents.json`: tag, display name, default topics). Unknown tags are refused (stops typos from creating ghost agents).
- **Pointer-only handoffs**: a bot never pastes facts into another bot's message. It writes `brain handoff --to travel "Book hotel for the May reunion" --ref nt-1a2b3c,dr-5a1c90 --due 2027-03-01` → appended (locked) to `data/rooms/travel.jsonl`. The receiving bot's own `brain turn --agent travel` shows unread handoffs in ≤ 45 tokens, then advances its read cursor.
- Every handoff must have an **actionable goal and a due date**; `brain due` shows handoffs past due.
- **Each bot keeps its own Tier 1 guards** (`data/guards.<agent>.md`) on top of the shared ones.
- Only the main bot talks to the owner about memory changes; helpers report back by handoff (`--to main`) with result ids.

---

## 12. Maintenance, Compaction ("Molting"), Backup and Box Hygiene

### 12.1 Schedule (one routine, minimal wake-ups)
| When | What | Cost |
|---|---|---|
| Every turn | `brain turn` (+ `remember` when needed) | 1–2 tool calls |
| Weekly (e.g. Sunday 6 AM local) | One routine runs `brain compact && brain test-recall && brain doctor && brain backup --verify` as a single shell command; message the owner **only** if a line says FAIL, or one line if something is overdue > 7 days | 1 short bot run per week |
| Monthly (first Sunday) | `brain train-triggers --from-misses` (proposals only), `brain asks --open` review | same run |
| After big imports | `brain reindex && brain test-recall` | on demand |

### 12.2 `brain compact` (weekly, script-only, no deletes of facts)
1. Expire facts past `expires` (status row, not deletion).
2. Merge exact duplicates that slipped in via `--force` (older → `superseded` by newer).
3. Recompute retention: `R = exp(-d / S)`, d = days since last use (cite ×1.5, expand ×1, recall ×0.2), `S = 14 × 1.6^uses` (cap 3650 days). Pinned/rules/open commitments = 1.0. Retention only **reorders**; it never removes.
4. Flag (don't change) facts over 200 chars, facts with broad or zero tags, entities with no aliases, aliases pointing to forgotten facts.
5. Rotate `events.jsonl`: rows older than 90 days → `archive/events-<yyyymm>.jsonl.gz` (keep summaries in `stats`).
6. Keep last 20 eval results, last 5 trigger-map versions, last 30 scratch molt files; older scratch files > 90 days are listed for the owner (not deleted).
7. `brain reindex` if drift is found.

### 12.3 Molting (keeping chats cheap)
Long conversations get expensive because every turn re-reads the history. When a chat passes ~20 owner turns (or the bot notices it is re-reading long history), run `brain molt`: it writes `scratch/molt-<date>.md` with open asks, due items, decisions made in this chat (ids), and in-progress work pointers, registers it as a draft, and prints the `dr-` id. The bot tells the owner one line: "This chat is getting long — starting fresh is cheaper; I've saved where we are (dr-…)". A new chat's first `brain turn` shows the molt pointer under DUE.

### 12.4 Box hygiene guard (never hit 100% disk or inodes)
- `brain doctor` checks `shutil.disk_usage('/workspace')` and `os.statvfs('/workspace')` (inodes = `f_files / f_ffree`): **WARN at 85%, FAIL at 95%** used, with the five largest files/folders under `/workspace` and `/tmp` that were created by the brain.
- The brain only ever deletes **its own** temp files (prefix `brain-tmp-` under `/tmp`) and **only** files it can prove it created. Anything else is reported to the owner, not deleted.
- Tests: each test uses a fresh `tempfile.mkdtemp(prefix='brain-tmp-')` with a **small fixture** (≤ 200 facts), never a copy of the live brain, and removes it in `tearDown`; a session check fails the run if any `brain-tmp-*` dir survives. (A design that copied the full brain per test wrote ~25 GB per run and filled the disk.)
- Before any big operation (harvest of many transcripts, backup), `doctor --quick` must show ≥ 2 GB free.
- Log files are size-capped (rotate at 5 MB).

### 12.5 Backup and restore
- `brain backup`: `tar.gz` of `data/`, `eval/`, `guards.md`, `triggers.json*` (not `derived/` — it rebuilds) into `/workspace/brain-backups/brain-<yyyymmdd-HHMM>.tgz` + a `.sha256`. Retention: 7 daily + 4 weekly + 6 monthly.
- `--verify`: open the archive, check sha256, count JSONL rows parse, compare active-fact count with live.
- **Off-box copy (recommended)**: upload the newest backup weekly to the owner's own cloud drive folder ("Brain Backups") through the assistant's drive connector, if there is one. Optional encryption: if `openssl` exists on the box, `openssl enc -aes-256-cbc -pbkdf2 -salt` with a passphrase kept in the app's vault — never in a file on the box. If neither a connector nor encryption is available, keep on-box backups only and say so in the weekly report.
- **Restore drill** (Phase 6 and quarterly): `brain backup --restore <file> --to /workspace/brain-restore-test` → `BRAIN_DIR=/workspace/brain-restore-test brain reindex && brain test-recall` → same Recall@5 and fact count as live → remove the drill folder.

### 12.6 `brain doctor` checks (each prints PASS/WARN/FAIL)
1 FTS5 available · 2 every JSONL parses (torn lines counted) · 3 index fresh (active facts = index rows) · 4 guards ≤ 40 tok · 5 no broad tags in live facts · 6 no secret-pattern hits · 7 no test rows in live data (`"test":true` or test agent tags) · 8 duplicates/conflicts count · 9 aliases → forgotten/missing facts = 0 · 10 last backup < 8 days and verifies · 11 disk/inode < 85% · 12 last test-recall ≥ 95% and < 8 days old · 13 turn coverage ≥ 95% (7 days) · 14 overdue commitments > 7 days listed.

---

## 13. Hard-Won Engineering Lessons (checklist for the builder)

1. **The start-of-turn call must be in the profile and audited.** Optional means skipped (23% coverage observed). `brain stats` shows coverage; doctor fails below 95%.
2. **Caps live in code.** Every printer has a token budget and a test that feeds it 10× too much data and asserts the cap holds.
3. **Broad tags and "helpful" extra triggers bloat recall.** One generic tag on a few hundred facts pushed a single topic load from ~900 to ~5,400 tokens. Stop-list + narrow tags + entities.
4. **Owner's newest decisions win.** Reserve a lane for them; never let an older, longer fact crowd out yesterday's correction.
5. **Read back before you claim.** `REMEMBERED <id>` only after the row is on disk at the resolved live path.
6. **Tests must be hermetic.** Mark test rows, refuse test writes into the live folder, and quarantine (hide at read time, don't delete) anything that leaks — then fix the leak.
7. **One `write()` per row under `flock`; `os.replace` for whole-file JSON.** No torn lines, no half-written maps.
8. **Supersede, don't append contradictions.** Conflict detection at write time is cheaper than confusion at read time.
9. **Rejected registry** stops re-proposing what the owner already turned down.
10. **Ask tracker**: every owner request is open until there is evidence it was delivered. Weekly: close or re-date anything older than 7 days.
11. **Don't trust system extras** (e.g. a dictionary file) to exist on the box; vendor tiny wordlists inside the code.
12. **Every feature has `BRAIN_NO_<FEATURE>=1`** and every change starts with `brain backup`.
13. **Measure before claiming savings** (§10.2).
14. **Keep the brain's footprint tiny** and never park durable files in build/dist/out/target/coverage or dot-cache folders.
15. **Clean up after yourself**: temp copies and exports are removed once a verified copy exists elsewhere.

---

## 14. Phased Implementation and Acceptance Test Plan

Each phase ends with `brain backup` and a one-line report to the owner. Tests use stdlib `unittest` (`python3 -m unittest discover -s /workspace/brain/tests`) in temp dirs.

| Phase | Build | Acceptance (all must pass) |
|---|---|---|
| **1 — Foundations** | `init`, store (locked append, latest-row-wins, atomic JSON), fact schema, `remember / supersede / forget / expand / q`, secret scan, broad-tag stop-list, dup/conflict checks, `reindex` | Unit tests green. 50-process append test: 50 rows, 0 torn. `remember` prints `REMEMBERED` only after read-back (test kills the write mid-way → `FAILED`). Exact dup refused; near-dup refused without `--force`; conflict suggests supersede. Secret samples (Luhn card, SSN pattern, "password:") refused. Deleting `derived/` then `reindex` restores identical `q` results. |
| **2 — Recall engine** | Tier 1 guards, Tier 2 trigger map (manual seed), Tier 3 scorer + two-lane packer, `turn`, `due`, rejected registry | `turn` output ≤ 300 tok on a 2,000-fact fixture fed a 2,000-word message (cap test). Guards ≤ 40 tok. Superseded/forgotten never appear without `--history`. Rejected hit prints outside cap. **Cold-start p95 < 150 ms** over 50 runs (measured with `time.perf_counter` around a subprocess call). |
| **3 — Phase 0 harvest** | `harvest collect/normalize/review/apply` over H1–H5 | Every harvested fact has created date, source, type, 1–4 narrow tags, ≥ 1 entity (except notes). 0 secrets stored. Review sheet produced; owner's answers applied. Tally line reported. Spot-check: owner confirms 10 random facts are right (≥ 9/10). |
| **4 — Training & self-test** | `train-triggers`, `test-recall` (+ `--tune`), `miss`, citation audit | ≥ 30 cases, ≥ 30% holdout. **Holdout Recall@5 ≥ 95%**, p95 tokens ≤ 250, 0 negative-case leaks, p95 latency < 150 ms. `miss` adds an alias and a case, and the same prompt then recalls the fact. |
| **5 — Profile & operations** | §9 block applied (owner OK), `stats`, `compact`, `molt`, weekly routine, `doctor` | After 3 days of normal use: turn coverage ≥ 95%; **citation audit**: 20 random replies that used memory all end with `[Cited: …]` and every cited id exists and was recalled or expanded that turn (0 invented ids). `doctor` 14/14 PASS. Weekly routine ran once and stayed silent on PASS. |
| **6 — Resilience** | backup retention, off-box copy (if available), restore drill, disk/inode guard, optional multi-bot | Restore drill reproduces fact count and Recall@5 exactly. Simulated 96% disk (fake `statvfs` in test) → doctor FAIL with largest-items list, no deletion of non-brain files. Test suite leaves 0 `brain-tmp-*` dirs. (Multi-bot, if used: handoff appears in the helper's `turn` once, cursor advances, unknown agent tag refused.) |

### 14.1 Report format to the owner (per phase)
`Phase 4 done: recall finds the right fact 96.7% of the time (target 95%), average 142 tokens, 88 ms. 12 nicknames learned. Details: /workspace/brain/scratch/phase4-2026-12-14.md`

---

## 15. Standing Rules, Preflight and Fleet Check (v1.1)

Prose in a profile is not a guarantee. Four failures show up in real fleets: `@handles` are not normalised, so the rule misses the message; the recall cap or the repeat-start delta (`unchanged since HH:MM`, within `BRAIN_DELTA_MINUTES`, default 30) hides it; an intake that saves and then searches gets only the new note; a single truncated JSONL line crashes the monitor and the miss goes unreported. This section is the code for those failures. Every piece has `BRAIN_NO_<FEATURE>=1` (P11).

### 15.1 Standing rules (`data/standing_rules.json`)

A rule has `id`, `text`, `handles`, `aliases`, `keywords`, `agents`, `pinned` and `status`. Handle keys fold case and accents and drop `@`, `_` and `-`, so `@Acme_Brand` and `acme-brand` are one key. A spaced phrase is an alias, matched on word boundaries. A pinned rule is shown on every turn for its agents (or for every agent, when `agents` is empty). A rule that lists agents does not fire for other agents.

`brain turn` prints matching rules in full **after** the capped recall block and **after** a delta line. The text is never trimmed to `--max-tokens`. `brain remember` / `brain capture` matches **before** appending and prints hits above `REMEMBERED`, including when the write is then refused.

`brain standing-check --query "..." --handle @acme_brand --expect sr-acme-voice` exits 0 when every expected id fires and 3 when one does not. With no sample, it runs the file's `probes` list. `BRAIN_NO_STANDING=1` stops injection only; probes still read the registry.

### 15.2 Hard rules (`data/hard_rules.json`) and `brain preflight`

Rules name the `actions` they gate and any of: `allow_transport`, `deny_transport`, `require_attachment`, `allow_agents`, and `predicates` (`equals`, `nonempty`, `file`, `agent`, `deny`, `regex`). Unknown predicate ops fail closed. The attachment check requires a non-empty file and does not read it.

`brain preflight --action publish --transport approved-channel --attachment ./brief.md` prints `PREFLIGHT OK` or, on stderr, `FAILED: <id>: <reason>` for every violated rule and exits 2. `brain turn` pins a compact `HARD:` line (every id, summaries shortened to fit about 60 tokens). `BRAIN_NO_PREFLIGHT=1` skips the gate. `BRAIN_NO_HARD=1` omits the pin.

### 15.3 Fleet check (`brain fleet-check`, zero model calls)

`data/fleet.json` sets `adoption_target` (default 0.70), `window_days` and `agents`. The check:

1. Runs standing-rule probes. A miss fails the run.
2. Scores adoption as the fraction of configured agents with a `turn` or `checkin` event inside the window. Under the target fails the run (exit 3) and names the missing agents.
3. Reads `events.jsonl` per line. A truncated, undecodable or non-object line is skipped and reported (`LOG skipped N`). Later lines still count. The skip itself is not a failure.

`BRAIN_NO_FLEET=1` exits 0 without checking. `--target` and `BRAIN_FLEET_TARGET` override the threshold. No configured agents reports `ADOPTION n/a` and does not fail.

---

## Appendix A — Reference snippets

### A.1 Token estimate and cap enforcement
```python
def tok(s: str) -> int: return len(s) // 4
def enforce_cap(lines, cap):
    out, used = [], 0
    for l in lines:
        t = tok(l) + 1
        if used + t > cap: continue           # skip, try smaller lines (greedy knapsack)
        out.append(l); used += t
    return out, used
```

### A.2 Recall core (sketch)
```python
def recall(msg, db, tmap, budget=250, history=False):
    q = normalise(msg)
    trig = tmap.match(q)                                  # {fact_id: alias_strength}
    terms = [t for t in q.split() if t not in tmap.stop] + tmap.topic_expand(q)
    fts = db.execute("select f.id, bm25(facts_fts) from facts_fts join facts f on f.rowid = facts_fts.rowid "
                     "where facts_fts match ? order by bm25(facts_fts) limit 40", (' OR '.join(f'"{t}"' for t in terms),)).fetchall() if terms else []
    cand = set(trig) | {i for i, _ in fts}
    rows = {r['id']: r for r in db.execute(f"select * from facts where id in ({','.join('?'*len(cand))})", list(cand))} if cand else {}
    if not history: rows = {k: v for k, v in rows.items() if v['status'] == 'active'}
    scored = sorted(((score(r, trig.get(i, 0), fts, terms, tmap.weights), i) for i, r in rows.items()), reverse=True)
    scored = floor(scored, tmap.weights['floor_ratio'])
    laneA = [rows[i] for s, i in scored if is_recent_owner_directive(rows[i])]
    laneB = [rows[i] for s, i in scored if rows[i] not in laneA]
    a, used = enforce_cap([line(r) for r in laneA], min(80, budget))
    b, used_b = enforce_cap([line(r) for r in laneB], budget - used)
    return a + b
```

### A.3 `brain turn` ask id
`ir-` + 6 hex of `sha1(tid + "|" + message)` — stable, so re-running the same turn doesn't double-log.

### A.4 Eval case generator (sketch)
For each active fact with an entity: pick one alias of each kind available (name, nickname, relationship, generic head noun) and fill 2–3 templates for its type (birthday → "When is {alias}'s birthday?", "What should I get {alias}?"; thing → "Is the {alias} due for service?"; routine → "What do I do every {day}?"). Add 4 negative prompts (weather, news, math, jokes). Shuffle with a fixed seed; 70/30 train/holdout split stratified by kind.

---

## Appendix B — Example first week

| Day | What happens |
|---|---|
| 1 | Phases 1–2 built and tested; owner sees two one-line reports. |
| 2 | Phase 0 harvest; owner answers the review sheet (people, nicknames, 8 conflicts) in one reply. |
| 3 | Phase 4 training reaches holdout Recall@5 ≥ 95%; owner approves the profile block. |
| 4–6 | Normal use; the bot learns 3–5 new aliases from "you forgot…" corrections. |
| 7 | Weekly routine runs compact + test-recall + doctor + backup; stays silent on PASS. Phase 6 restore drill passes. |

*End of specification.*
