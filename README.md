# Agent Brain

**Persistent local memory and self-training trigger recall for AI assistants.**
Zero dependencies: Python 3.10+ standard library and SQLite FTS5. No servers, no embeddings, no API keys.

[![tests](https://github.com/T-Kinney/agent-brain/actions/workflows/ci.yml/badge.svg)](https://github.com/T-Kinney/agent-brain/actions/workflows/ci.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Your assistant forgets what you told it last week, or burns 5-8 tool calls per turn searching memory, transcripts and
files to find out. Agent Brain replaces all of that with **one call at the start of every turn** that prints the few
facts that matter, hard-capped at **250 tokens**:

```text
$ brain turn "Is the truck due for an oil change?" --tid t42
TURN ir-3c1f0a tid=t42 clauses=1 logged
GUARDS: No purchases, sends, posts or deletes without the owner's OK. · Never store passwords, card numbers or ID numbers.
DUE: nt-0c4e77 OVERDUE 3d Call Dr. Patel's office to schedule the six-month checkup
RECALL:
[nt-3f9a1c] Blue pickup (F-150): oil change every 7,500 miles at the dealer on Main St; last at 48,200 mi.
[nt-91aa07] Tire rotation for the blue pickup is due with the next oil change.
(2 facts, 49 tok; more: brain q "truck oil change" · brain expand <id>)
```

"Truck" never appears in those facts. The trigger map learned it, and it learns from **your** facts: nicknames
(Bob → Robert), relationships ("my daughter" → Maria) and the words you actually use.

## Quick start

```bash
git clone https://github.com/T-Kinney/agent-brain && cd agent-brain
python3 brain init && python3 brain remember "Prefers Saturday-morning appointments; avoid Mondays." --type preference --tags scheduling
```

Then `python3 brain turn "when should I book the dentist?"` (or `chmod +x brain` and use `./brain`). Set `BRAIN_DIR` to choose where the brain lives (default
`~/agent-brain`; on a Grok Bot box use `/workspace/brain`). `python3 brain init --link` installs a `brain` launcher in
`~/.local/bin`. Or `pip install .` for a `brain` console script.

## Give it to your assistant

**[SPEC.md](SPEC.md) is written to be handed straight to an AI assistant** (Grok Bot, Claude, ChatGPT, Cursor, Codex,
or any agent with a shell and a persistent folder). Paste its Quick-Start Prompt with the file and the assistant will:

1. Build or install the brain and run each phase's acceptance tests.
2. **Harvest everything it already knows about you** (its memory, past conversations, files, routines) into small,
   dated facts, and show you the people, places and nicknames it found so you can correct them.
3. Train the trigger map on that data and test itself until it finds the right fact **at least 95% of the time within
   250 tokens**, on a held-out test set it never tuned on.
4. Propose a short standing-instructions block for its profile (one `brain turn` per turn, save before replying,
   cite fact ids) and ask before applying it.

## How recall works

| Tier | What | Cost |
|---|---|---|
| **1. Standing guards** | Up to 6 hard rules (money, sending, deleting, tone), always printed | ≤ 40 tokens |
| **2. Entity & alias triggers** | Longest-first matching of names, nicknames, relationships and phrases from `triggers.json`, mined from your own facts by `brain train-triggers` | 0 model calls |
| **3. Hybrid scorer** | SQLite FTS5 BM25 + alias hit + query coverage + tag/topic match + recency + priority + use-based retention, with a noise floor | ~1 ms |

Packing is a two-lane greedy knapsack: your recent rules, decisions and preferences get a reserved lane, then
everything else by score until the budget is spent. Over-cap text is **cut, never spilled**. Multi-part messages are
ranked per clause and interleaved so "check the furnace filter and when Ava's birthday is" finds both.

When recall misses, `brain miss "<your exact words>" --expected <id>` adds your phrasing as an alias and records a
test case, so the same miss can't happen twice.

## Why prose rules disappear

A standing instruction that lives only in a profile or a chat is not a rule a fleet can count on:

- **`@handles` do not survive search.** `@Acme_Brand`, `acme_brand` and `ACME-BRAND` are different strings to a keyword search, so the rule never matches the message the agent actually received.
- **Token caps and repeat-start deltas drop it.** Recall is hard-capped, and a second start within 30 minutes prints `unchanged since HH:MM` instead of the previous block. A rule that lived inside that block is gone, even though the rule did not change.
- **Saving before recalling shadows it.** An intake that writes the new note and then searches often gets that note back as the only hit. The standing rule was the thing the agent needed before the write.
- **One bad log line silences the monitor.** A JSONL row cut off when the disk fills raises, the health check crashes, and nobody notices that check-ins stopped or that a probe no longer fires.

Standing rules, the preflight gate and `brain fleet-check` are the code for those four failures. Each one turns off with `BRAIN_NO_<FEATURE>=1` (see SPEC P11).

## Standing rules

`data/standing_rules.json` is the registry. A rule matches a normalised `@handle` (`@Acme_Brand`, `acme_brand` and `ACME-BRAND` are the same key), an alias phrase, or an action keyword. A rule with `"pinned": true` is always shown to the agents listed on it (or to every agent, when it lists none). Rules that name agents do not fire for anyone else.

Matching rules are printed in full **after** the capped recall block, on every `brain turn`, including a repeat start that delta-hides unchanged facts. Nothing in that block is trimmed to `--max-tokens`.

```bash
brain standing add "When speaking as @acme_brand, use the published voice guide." \
  --id sr-acme-voice --handles @acme_brand --aliases "acme brand" --keywords publish,post
brain standing add "Ops-bot never restarts a unit without a work order id." \
  --id sr-ops-pin --agents ops-bot --pin
brain standing-check --query "post as @Acme_Brand" --expect sr-acme-voice
```

`brain remember` and `brain capture` run the same match **before** the write and print any hit above `REMEMBERED`, including when the save is then refused as a duplicate. Configured probes live under `probes` in the same file; `brain standing-check` with no sample query runs them and exits 3 when an expected id does not fire.

`BRAIN_NO_STANDING=1` stops injection into `turn` and `remember`. Probes still evaluate the registry. `BRAIN_NO_DELTA=1` prints the full recall block on a repeat start. `BRAIN_DELTA_MINUTES` changes the 30-minute window.

## Hard rules and preflight

`data/hard_rules.json` is the machine-checkable list: allowed transport, a required non-empty attachment, an agent allow-list, and small declarative predicates (`equals`, `nonempty`, `file`, `agent`, `deny`, `regex`). There is no expression evaluator.

`brain turn` pins one compact `HARD:` line so the session sees every rule id. Long summaries are shortened; the ids are not dropped. `brain preflight --action <action>` checks the rules that name that action and exits **2** with one `FAILED: <id>: <reason>` line per violation.

```bash
brain preflight --action publish --transport approved-channel \
  --attachment ./brief.md --message "brief attached" --set ticket=WO-100 \
  --agent publisher-bot
```

```json
{
  "id": "hr-publish-channel",
  "summary": "Publish only on the approved channel with the brief attached.",
  "actions": ["publish", "post"],
  "allow_transport": ["approved-channel"],
  "require_attachment": true,
  "allow_agents": ["publisher-bot", "ops-bot"],
  "predicates": [{"op": "nonempty", "field": "message"}]
}
```

`BRAIN_NO_PREFLIGHT=1` makes preflight exit 0 without checking. `BRAIN_NO_HARD=1` omits the pin line. The gate does not read attachment contents, only that the path is a non-empty file.

## Fleet check (no model calls)

`brain fleet-check` is a local, zero-LLM pass over `data/fleet.json`, the standing-rule probes, and `events.jsonl`:

- Every configured probe must still fire.
- The share of configured agents with a `turn` or `checkin` event inside the window must meet `adoption_target` (default **70%**).
- A truncated, undecodable or otherwise malformed JSONL line is skipped and counted (`LOG skipped N malformed lines`). It does not abort the check or hide later rows.

```json
{"adoption_target": 0.70, "window_days": 7, "agents": ["publisher-bot", "ops-bot"]}
```

Exit 0 on `FLEET PASS`, 3 on `FLEET FAIL`. `BRAIN_NO_FLEET=1` skips the check. `--target` or `BRAIN_FLEET_TARGET` overrides the threshold for one run. An empty agent list does not fail; the report says adoption is not applicable.

## What the tests show

The suite runs on a synthetic 47-fact personal-assistant brain (people, pets, cars, appliances, appointments, bills):

- **34/34 hand-written realistic prompts** recall the right fact in the top 5, including nicknames, relationships,
  vague references and multi-part questions; 0 of 4 off-topic prompts leak a personal fact.
- **Token cap holds** on a 2,000-fact brain fed a 2,000-word message (recall ≤ `--max-tokens`, whole turn ≤ cap + 50).
- **Cold start** for `brain turn` in a fresh process: about 33 ms p95 on our test machine (gate: < 150 ms).
- 50 parallel writers produce 50 intact rows; backups round-trip with SHA-256 verification.

Fewer tokens per lookup is not the same as a lower bill. Compare your plan's usage page for two comparable weeks
before claiming savings (SPEC.md §10.2).

## Commands

| Command | Purpose |
|---|---|
| `brain init` | Create folders, files and index; refuses folders that get wiped (build, dist, out, target, coverage, .cache) |
| `brain turn "<msg>" --tid <id>` | **The one start-of-turn call**: logs the ask, prints guards + due + recall (≤ 250 tok) + rejected-before hits |
| `brain remember "<fact>"` | Save one fact: secret scan, duplicate/near-duplicate/conflict checks, read-back, then `REMEMBERED <id>` |
| `brain q "<words>"` / `brain recall "<msg>"` | Search facts / recall block without logging |
| `brain expand <id>` | Full fact, body file and supersede history |
| `brain supersede <id> "<new>"` | Replace a fact and keep its history |
| `brain forget <id> --why "..."` | Hide from recall (`--purge` physically removes it) |
| `brain done` / `redate` / `due` | Commitments: close with evidence, re-date with a reason, list overdue and upcoming |
| `brain guard [add\|rm]` | Tier 1 standing guards (max 6 × 12 words, 40 tokens) |
| `brain standing [add\|rm]` | Standing-rule registry (`@handle`, alias, keyword, agent pin) |
| `brain standing-check` | Probe that configured rules still fire (exit 3 on a miss) |
| `brain hard [add\|rm]` | Hard-rule summaries pinned on every turn |
| `brain preflight --action <action>` | Gate an action; exit 2 with the rule id and the reason |
| `brain fleet-check` | 0-LLM probe and check-in adoption check (exit 3 on FAIL) |
| `brain reject "<idea>" --why "..."` | Tried-and-rejected registry; hits print on every matching turn |
| `brain draft <topic> <file>` | Index a deliverable so it's recallable |
| `brain asks --open` / `deliver` / `cite` | Ask tracker and citation audit |
| `brain harvest apply <file.jsonl>` | Phase 0 import of the facts your assistant harvested, with a review sheet for conflicts |
| `brain train-triggers [--apply]` | Mine aliases, nicknames, relationships and topic words from your facts |
| `brain test-recall [--tune]` | Recall@5 benchmark with train/holdout split, token and latency gates (exit 3 on FAIL) |
| `brain miss "<words>" --expected <id>` | Learn from a missed recall |
| `brain compact` | Weekly: expire, merge exact duplicates, retention scores, rotate event log, VACUUM |
| `brain molt` | Handoff snapshot when a chat gets long (cheaper fresh start) |
| `brain doctor [--fix]` | 15 health checks: integrity, index drift, secrets, disk and inode headroom, backup age, recall score |
| `brain backup` / `brain restore <file>` | `.tgz` + SHA-256, 7 daily / 4 weekly / 6 monthly retention, path-traversal-safe restore |
| `brain reindex` / `brain stats` | Rebuild the derived index / usage telemetry |

Every command exits 0 on success, 2 on a validation failure (`FAILED: ...` on stderr) and 3 on a failed health or
recall check. Most accept `--json`.

## Data layout

```text
$BRAIN_DIR/
├── data/          source of truth: facts.jsonl (append-only, latest row wins), events, asks, rejected,
│                  drafts, triggers.json (versioned), guards.md, profile.md, bodies/,
│                  standing_rules.json, hard_rules.json, fleet.json
├── derived/       brain.db (SQLite + FTS5): safe to delete, rebuilt by brain reindex
├── eval/          recall_cases.jsonl and the last 20 test-recall results
├── scratch/       long reports and molt snapshots
└── archive/       rotated event logs (gzip)
```

## Safety

- **Secrets are refused at write time**: card numbers (Luhn), ID-number patterns, "password: ...", API keys and
  tokens, routing/account pairs, long token-like strings. Store "card ending 4421 pays the electric bill", never the number.
- **No "saved" without proof**: `REMEMBERED <id>` prints only after the row is read back from disk and found in the index.
- **Append-only with file locks**: one `write()` per row under `flock`, atomic `os.replace` for whole files.
- **Hermetic tests**: `BRAIN_TEST=1` refuses writes into the live brain; every test runs in a temp folder.
- The brain never deletes anything it didn't create, and `doctor` only reports disk pressure.

## Development

```bash
python3 -m pip install pytest   # the only dev dependency
python3 -m pytest
```

CI runs the suite on Python 3.10, 3.11 and 3.12.

## License

MIT. Published as open source by **Ryker Phoenix LLC**. Issues and pull requests welcome.
