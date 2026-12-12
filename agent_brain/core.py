"""Brain: the fact store, its write contract and lifecycle operations."""
import hashlib
import json
import os
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from . import guards as G
from . import store
from .text import is_number, query_terms, tok, words

TYPES = ("person", "preference", "rule", "decision", "event", "commitment",
         "routine", "place", "thing", "project", "note")
UNSAFE_NAMES = frozenset({"build", "dist", "out", "coverage", "target", "node_modules", ".cache", ".next"})
MAX_SUMMARY = 200
MAX_BODY_BYTES = 200_000
MAX_GUARDS = 6
GUARD_WORDS = 12
GUARD_TOKENS = 40
DUE_TOKENS = 40

DEFAULT_GUARDS = """# Tier 1 standing guards: at most 6 bullets, 12 words each, 40 tokens rendered.
- No purchases, sends, posts or deletes without the owner's OK.
- Never store passwords, card numbers or ID numbers.
- Keep answers short and plain.
"""
DEFAULT_PROFILE = """# Owner profile snippet (keep under 120 tokens). Printed by: brain turn --profile
- Preferred name:
- Time zone:
- Household:
- Answer style:
- Top standing preferences:
"""


class BrainError(Exception):
    def __init__(self, message, code=2):
        super().__init__(message)
        self.code = code


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def parse_ts(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return dt.astimezone() if dt.tzinfo is None else dt


def age_days(value, now=None):
    dt = parse_ts(value)
    if dt is None:
        return 365.0
    now = now or datetime.now().astimezone()
    return max(0.0, (now - dt).total_seconds() / 86400.0)


def sha1(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def norm_key(text):
    return " ".join(words(text))


def default_root():
    return Path(os.environ.get("BRAIN_DIR") or (Path.home() / "agent-brain")).expanduser()


def live_root():
    return Path(os.environ.get("BRAIN_LIVE_DIR") or (Path.home() / "agent-brain")).expanduser()


def unsafe_part(path):
    for part in Path(path).resolve().parts:
        if part.lower() in UNSAFE_NAMES:
            return part
    return None


def due_label(delta):
    if delta < 0:
        return "OVERDUE %dd" % -delta
    return "TODAY" if delta == 0 else "in %dd" % delta


def _date(value, name):
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        raise BrainError("%s must be a date like 2026-12-31, got '%s'" % (name, value))


def _jaccard(a, b):
    return len(a & b) / len(a | b) if a and b else 0.0


def _numbers(ws):
    return {w for w in ws if is_number(w)}


def _cut(line, cap):
    return line if tok(line) <= cap else line[: cap * 4 - 1] + "\u2026"


class Brain:
    def __init__(self, root=None, agent="main"):
        self.root = Path(root or default_root()).expanduser().resolve()
        self.agent = agent or "main"
        self.data = self.root / "data"
        self.facts_path = self.data / "facts.jsonl"
        self.events_path = self.data / "events.jsonl"
        self.asks_path = self.data / "asks.jsonl"
        self.rejected_path = self.data / "rejected.jsonl"
        self.drafts_path = self.data / "drafts.jsonl"
        self.triggers_path = self.data / "triggers.json"
        self.guards_path = self.data / "guards.md"
        self.profile_path = self.data / "profile.md"
        self.standing_path = self.data / "standing_rules.json"
        self.hard_rules_path = self.data / "hard_rules.json"
        self.fleet_path = self.data / "fleet.json"
        self.last_standing = []
        self.bodies = self.data / "bodies"
        self.derived = self.root / "derived"
        self.db_path = self.derived / "brain.db"
        self.eval_dir = self.root / "eval"
        self.cases_path = self.eval_dir / "recall_cases.jsonl"
        self.results_dir = self.eval_dir / "results"
        self.scratch = self.root / "scratch"
        self.archive = self.root / "archive"
        self._index = None

    # -- setup ------------------------------------------------------------------
    def is_initialised(self):
        return self.facts_path.exists()

    def require(self):
        if not self.is_initialised():
            raise BrainError("no brain at %s (run: brain init, or set BRAIN_DIR)" % self.root)

    def check_writable(self):
        if os.environ.get("BRAIN_TEST") == "1" and self.root == live_root().resolve():
            raise BrainError("BRAIN_TEST=1 refuses to write into the live brain at %s" % self.root)

    def index(self):
        if self._index is None:
            from .index import Index
            self._index = Index(self)
        return self._index

    def close(self):
        if self._index is not None:
            self._index.close()
            self._index = None

    def init(self, allow_unsafe=False):
        bad = unsafe_part(self.root)
        if bad and not allow_unsafe:
            raise BrainError("refusing to create a brain inside a '%s' folder: build/dist/out/target/coverage and "
                             "cache folders are routinely wiped. Pick another path or pass --allow-unsafe." % bad)
        self.check_writable()
        import sqlite3
        try:
            sqlite3.connect(":memory:").execute("create virtual table t using fts5(x)")
        except sqlite3.OperationalError:
            raise BrainError("this Python's SQLite was built without FTS5", 3)
        for d in (self.data, self.bodies, self.derived, self.eval_dir, self.results_dir, self.scratch, self.archive):
            d.mkdir(parents=True, exist_ok=True)
        created = []
        for p in (self.facts_path, self.events_path, self.asks_path, self.rejected_path, self.drafts_path):
            if not p.exists():
                p.touch()
                created.append(p.name)
        if not self.guards_path.exists():
            store.atomic_write(self.guards_path, DEFAULT_GUARDS)
            created.append(self.guards_path.name)
        if not self.profile_path.exists():
            store.atomic_write(self.profile_path, DEFAULT_PROFILE)
            created.append(self.profile_path.name)
        if not self.triggers_path.exists():
            from . import triggers
            store.atomic_write_json(self.triggers_path, triggers.empty_map())
            created.append(self.triggers_path.name)
        from . import fleet, hardrules, standing
        for path, payload in (
                (self.standing_path, standing.empty_registry),
                (self.hard_rules_path, hardrules.empty_rules),
                (self.fleet_path, fleet.empty_fleet)):
            if not path.exists():
                store.atomic_write_json(path, payload())
                created.append(path.name)
        self.index().rebuild()
        return created

    # -- reads ------------------------------------------------------------------
    def facts(self):
        return store.latest(store.read_rows(self.facts_path)[0])

    def get(self, fid, facts=None):
        facts = self.facts() if facts is None else facts
        if fid not in facts:
            raise BrainError("unknown id %s" % fid)
        return facts[fid]

    def active_facts(self, facts=None):
        facts = self.facts() if facts is None else facts
        return [f for f in facts.values() if f.get("status") == "active"]

    def drafts(self):
        return store.latest(store.read_rows(self.drafts_path)[0])

    def log(self, ev, **kw):
        row = {"ts": now_iso(), "ev": ev, "agent": self.agent}
        row.update(kw)
        try:
            store.locked_append(self.events_path, row, durable=False)
        except OSError:
            pass

    @staticmethod
    def _new_id(prefix, seed, taken):
        n = 0
        while True:
            fid = "%s-%s" % (prefix, sha1(seed + ("#%d" % n if n else ""))[:6])
            if fid not in taken:
                return fid
            n += 1

    # -- the write contract ------------------------------------------------------
    def _validate(self, summary, type_, tags, entities, priority):
        if not summary:
            raise BrainError("summary is empty")
        if len(summary) > MAX_SUMMARY:
            raise BrainError("summary is %d chars (max %d): split it into two facts or move detail into --body <file>"
                             % (len(summary), MAX_SUMMARY))
        if type_ not in TYPES:
            raise BrainError("type must be one of: %s" % ", ".join(TYPES))
        why = G.check_tags(tags) or G.check_entities(entities)
        if why:
            raise BrainError(why)
        if priority not in (1, 2, 3):
            raise BrainError("priority must be 1, 2 or 3")

    @staticmethod
    def _find_similar(summary, entities, candidates):
        import difflib
        ws = set(words(summary))
        nums = _numbers(ws)
        base = ws - nums
        key = norm_key(summary)
        for f in candidates:
            fws = set(words(f.get("summary", "")))
            fnums = _numbers(fws)
            jb = _jaccard(base, fws - fnums)
            shared = set(entities) & set(f.get("entities") or [])
            if nums and fnums and nums != fnums and jb >= 0.6 and (shared or jb >= 0.8):
                return "CONFLICT", f
            ja = _jaccard(ws, fws)
            if ja >= 0.8 or (ja >= 0.5 and difflib.SequenceMatcher(None, key, norm_key(f.get("summary", ""))).ratio() >= 0.85):
                return "NEAR-DUPLICATE", f
        return None, None

    def remember(self, summary, type="note", tags=(), entities=(), priority=2, due=None, expires=None, pin=False,
                 force=False, source="cli", body=None, created=None, supersedes=None, dry_run=False):
        self.require()
        self.check_writable()
        summary = " ".join(str(summary or "").split())
        tags = list(dict.fromkeys(t.strip().lower() for t in tags if t and t.strip()))
        entities = list(dict.fromkeys(e.strip().lower() for e in entities if e and e.strip()))
        priority = int(priority) if priority is not None else 2
        self._validate(summary, type, tags, entities, priority)
        due = _date(due, "due")
        expires = _date(expires, "expires")
        body_text = None
        if body:
            bp = Path(body).expanduser()
            if not bp.is_file():
                raise BrainError("body file not found: %s" % body)
            if bp.stat().st_size > MAX_BODY_BYTES:
                raise BrainError("body file is larger than %d bytes; store a pointer instead" % MAX_BODY_BYTES)
            body_text = bp.read_text(encoding="utf-8", errors="replace")
        reason = G.secret_reason(" ".join([summary] + tags + entities + [body_text or ""]))
        if reason:
            raise BrainError("looks like a secret (%s); not stored. Keep credentials in a password manager." % reason)
        if created is not None and parse_ts(created) is None:
            raise BrainError("created must be an ISO date/time, got '%s'" % created)
        # Recall standing rules before the write, so a new note cannot be the only hit.
        self.last_standing = self._preview_standing(summary)
        facts = self.facts()
        live = [f for f in facts.values() if f.get("status") == "active" and f["id"] != supersedes]
        key = norm_key(summary)
        for f in live:
            if norm_key(f.get("summary", "")) == key:
                raise BrainError("DUPLICATE %s (exact match; nothing written)" % f["id"])
        if not force:
            kind, f = self._find_similar(summary, entities, live)
            if kind == "CONFLICT":
                raise BrainError('CONFLICT %s: "%s" -- use: brain supersede %s "<new text>"'
                                 % (f["id"], f["summary"][:80], f["id"]))
            if kind:
                raise BrainError('NEAR-DUPLICATE %s: "%s" -- pass --force to keep both, or brain supersede %s'
                                 % (f["id"], f["summary"][:80], f["id"]))
        ts = now_iso()
        created = created or ts
        fid = self._new_id("nt", summary + created, facts)
        row = {"id": fid, "v": 1, "type": type, "priority": priority, "created": created, "updated": ts,
               "tags": tags, "entities": entities, "summary": summary, "body_path": None,
               "source": source or "cli", "agent": self.agent, "supersedes": supersedes,
               "status": "active", "due": due, "expires": expires, "pinned": bool(pin)}
        if os.environ.get("BRAIN_TEST") == "1":
            row["test"] = True
        if dry_run:
            return row
        if body_text is not None:
            self.bodies.mkdir(parents=True, exist_ok=True)
            store.atomic_write(self.bodies / ("%s.md" % fid), body_text)
            row["body_path"] = "data/bodies/%s.md" % fid
        self._append_verified(row)
        self.log("remember", ids=[fid])
        return row

    def _append_verified(self, row):
        store.locked_append(self.facts_path, row)
        if self.facts().get(row["id"]) != row:
            raise BrainError("write of %s could not be read back from %s; treat it as NOT saved"
                             % (row["id"], self.facts_path))
        idx = self.index()
        idx.upsert(row)
        if not idx.has(row["id"]):
            raise BrainError("%s is on disk but missing from the index; run: brain reindex" % row["id"])

    def _update(self, fid, facts=None, **changes):
        old = self.get(fid, facts)
        row = dict(old)
        row.update(changes)
        row["v"] = int(old.get("v", 1)) + 1
        row["updated"] = now_iso()
        self._append_verified(row)
        return row

    # -- lifecycle -----------------------------------------------------------------
    def supersede(self, old_id, summary, type=None, tags=None, entities=None, priority=None, **kw):
        self.check_writable()
        facts = self.facts()
        old = self.get(old_id, facts)
        if old.get("status") == "superseded":
            raise BrainError("%s is already superseded by %s" % (old_id, old.get("superseded_by")))
        if old.get("status") == "forgotten":
            raise BrainError("%s is forgotten; use brain remember instead" % old_id)
        new = self.remember(summary, type=type or old.get("type", "note"),
                            tags=tags if tags else old.get("tags") or [],
                            entities=entities if entities else old.get("entities") or [],
                            priority=priority if priority is not None else old.get("priority", 2),
                            supersedes=old_id, force=True, **kw)
        self._update(old_id, status="superseded", superseded_by=new["id"])
        self.log("supersede", ids=[old_id, new["id"]])
        return new

    def forget(self, fid, why, purge=False):
        self.require()
        self.check_writable()
        if not (why or "").strip():
            raise BrainError("--why is required (record the owner's words)")
        facts = self.facts()
        f = self.get(fid, facts)
        if purge:
            store.drop_ids(self.facts_path, [fid])
            if f.get("body_path"):
                try:
                    os.remove(self.root / f["body_path"])
                except FileNotFoundError:
                    pass
            self.index().remove(fid)
            self.log("purge", ids=[fid])
            return "PURGED"
        self._update(fid, facts, status="forgotten", why=why.strip()[:200])
        self.log("forget", ids=[fid])
        return "FORGOTTEN"

    def done(self, fid, evidence):
        if not (evidence or "").strip():
            raise BrainError("--evidence is required (what proves it is done)")
        f = self.get(fid)
        if f.get("status") != "active":
            raise BrainError("%s is %s, not active" % (fid, f.get("status")))
        self._update(fid, status="done", evidence=evidence.strip()[:200])
        self.log("done", ids=[fid])

    def redate(self, fid, new_due, why):
        if not (why or "").strip():
            raise BrainError("--why is required to re-date a commitment")
        self._update(fid, due=_date(new_due, "due"), redate_why=why.strip()[:200])
        self.log("redate", ids=[fid])

    def due_items(self, days=7, today=None):
        today = today or date.today()
        out = []
        for f in self.active_facts():
            if not f.get("due"):
                continue
            delta = (date.fromisoformat(f["due"]) - today).days
            if delta <= days:
                out.append((delta, f))
        out.sort(key=lambda x: (x[0], x[1]["id"]))
        return out

    def _due_line(self, cap=DUE_TOKENS):
        today = date.today()
        rows = self.index().db.execute(
            "SELECT id, summary, due FROM facts WHERE status='active' AND due IS NOT NULL AND due <= ? "
            "ORDER BY due, id", (today.isoformat(),)).fetchall()
        if not rows:
            return None
        parts = ["%s %s %s" % (r["id"], due_label((date.fromisoformat(r["due"]) - today).days), r["summary"][:60])
                 for r in rows]
        return _cut("DUE: " + " \u00b7 ".join(parts), cap)

    # -- Tier 1 guards ---------------------------------------------------------------
    def guards(self):
        try:
            lines = self.guards_path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        return [ln.strip()[2:].strip() for ln in lines if ln.strip().startswith("- ")]

    def _write_guards(self, items):
        rendered = "GUARDS: " + " \u00b7 ".join(items)
        if tok(rendered) > GUARD_TOKENS:
            raise BrainError("guards would render to %d tokens (max %d); shorten or remove one"
                             % (tok(rendered), GUARD_TOKENS))
        header = DEFAULT_GUARDS.splitlines()[0]
        store.atomic_write(self.guards_path, header + "\n" + "".join("- %s\n" % g for g in items))

    def add_guard(self, text):
        self.check_writable()
        text = " ".join(text.split())
        items = self.guards()
        if len(items) >= MAX_GUARDS:
            raise BrainError("already %d guards (max %d); remove one first" % (len(items), MAX_GUARDS))
        if len(text.split()) > GUARD_WORDS:
            raise BrainError("a guard is at most %d words; make it a priority-1 fact instead" % GUARD_WORDS)
        if G.secret_reason(text):
            raise BrainError("looks like a secret; not stored")
        self._write_guards(items + [text])

    def remove_guard(self, number):
        items = self.guards()
        if not 1 <= number <= len(items):
            raise BrainError("no guard #%d (have %d)" % (number, len(items)))
        del items[number - 1]
        self._write_guards(items)

    # -- rejected registry, drafts, asks -----------------------------------------------
    def reject(self, what, why, keywords=None):
        self.require()
        self.check_writable()
        if not (what or "").strip() or not (why or "").strip():
            raise BrainError("reject needs what and --why")
        kws = [norm_key(k) for k in (keywords or []) if norm_key(k)] or [norm_key(what)]
        rows = self.rejected()
        rid = self._new_id("rj", what + now_iso(), {r["id"] for r in rows})
        row = {"id": rid, "what": " ".join(what.split())[:200], "why": " ".join(why.split())[:200],
               "date": now_iso(), "keywords": kws, "agent": self.agent, "status": "active"}
        store.locked_append(self.rejected_path, row)
        return row

    def rejected(self):
        rows = store.latest(store.read_rows(self.rejected_path)[0])
        return [r for r in rows.values() if r.get("status", "active") == "active"]

    def _rejected_hits(self, msg):
        padded = " %s " % " ".join(words(msg))
        return [r for r in self.rejected() if any(" %s " % k in padded for k in r.get("keywords") or [])]

    def draft(self, topic, file, summary=None, tags=()):
        self.require()
        self.check_writable()
        p = Path(file).expanduser().resolve()
        if not p.is_file():
            raise BrainError("draft file not found: %s" % file)
        if not summary:
            with open(p, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if line.strip().strip("#").strip():
                        summary = line.strip().strip("#").strip()
                        break
        summary = " ".join((summary or p.name).split())[:120]
        if G.secret_reason(summary):
            raise BrainError("draft summary looks like a secret; not stored")
        topic = norm_key(topic).replace(" ", "-") or "draft"
        drafts = self.drafts()
        did = self._new_id("dr", topic + str(p) + now_iso(), drafts)
        row = {"id": did, "topic": topic, "path": str(p), "summary": summary,
               "tags": [t for t in tags if t][:4], "created": now_iso(), "status": "active", "agent": self.agent}
        store.locked_append(self.drafts_path, row)
        from .index import draft_row
        self.index().upsert(draft_row(row))
        self.log("draft", ids=[did])
        return row

    def log_ask(self, ir, tid, msg):
        idx = self.index()
        if idx.ask_seen(ir):
            return False
        text = msg if not G.secret_reason(msg) else "[redacted: looked like a secret]"
        ts = now_iso()
        store.locked_append(self.asks_path, {"ir": ir, "tid": tid, "ts": ts, "agent": self.agent,
                                             "text": text[:500]}, durable=False)
        idx.mark_ask(ir, tid, ts)
        return True

    # -- recall ------------------------------------------------------------------------
    def recaller(self):
        from . import triggers as T
        from .recall import Recaller
        retention = {}
        rp = self.derived / "retention.json"
        if rp.exists():
            try:
                retention = json.loads(rp.read_text(encoding="utf-8"))
            except ValueError:
                retention = {}
        return Recaller(self.index(), T.load(self.triggers_path), retention)

    def _preview_standing(self, text):
        from .standing import match_text
        try:
            return match_text(self.standing_path, text, agent=self.agent)
        except OSError:
            return []

    def _repeat_delta(self, ids, msg):
        """When this agent just ran the same message and recalled the same ids, return HH:MM.

        The message is compared by hash so the event log stays free of fact text.
        A different message is never collapsed, even when both recalls are empty.
        Standing rules are not part of ``ids`` and must not be hidden by this.
        ``BRAIN_NO_DELTA=1`` disables it. ``BRAIN_DELTA_MINUTES`` sets the window (default 30).
        """
        from .flags import off
        if off("DELTA"):
            return None
        try:
            window_min = float(os.environ.get("BRAIN_DELTA_MINUTES", "30"))
        except (TypeError, ValueError):
            window_min = 30.0
        prev = None
        for event in reversed(store.read_rows(self.events_path)[0]):
            if event.get("ev") == "turn" and event.get("agent") == self.agent and "recall_ids" in event:
                prev = event
                break
        if not prev or not prev.get("qhash"):
            return None
        ts = parse_ts(prev.get("ts"))
        if ts is None:
            return None
        age = (datetime.now().astimezone() - ts).total_seconds()
        if age > window_min * 60:
            return None
        if prev.get("qhash") != sha1(norm_key(msg))[:12]:
            return None
        if list(prev.get("recall_ids") or []) != list(ids):
            return None
        return ts.strftime("%H:%M")

    def turn(self, msg, tid=None, max_tokens=250, deep=False, peek=False, history=False, profile=False):
        """The one start-of-turn call: guards + hard rules + due + recall (hard-capped).

        Rejected hits and matching standing rules are appended in full, outside the
        recall token cap, including on a repeat start that delta-hides unchanged facts.
        """
        from . import hardrules, standing
        from .recall import PAST_CUES
        t0 = time.perf_counter()
        self.require()
        msg = msg or ""
        recall_cap = max(450, max_tokens) if deep else max_tokens
        total_cap = recall_cap + 50
        ir = "ir-" + sha1("%s|%s" % (tid or "", msg))[:6]
        rc = self.recaller()
        ranked, nclauses = rc.rank(msg, history=history)
        out = ["TURN %s tid=%s clauses=%d %s" % (ir, tid or "-", nclauses, "peek" if peek else "logged")]
        g = self.guards()
        if g:
            out.append(_cut("GUARDS: " + " \u00b7 ".join(g), GUARD_TOKENS))
        hard_line = hardrules.render_pin(self.hard_rules_path)
        if hard_line:
            out.append(hard_line)
        due = self._due_line()
        if due:
            out.append(due)
        if profile and self.profile_path.exists():
            out.append(_cut("PROFILE: " + " ".join(self.profile_path.read_text(encoding="utf-8").split()), 120))
        used = sum(tok(x) + 1 for x in out)
        budget = max(0, min(recall_cap, total_cap - used - 26))
        lines, rused = rc.pack(ranked, budget)
        ids = [k for k, _ in lines]
        terms = query_terms(words(msg), rc.stop)
        delta_at = None if peek else self._repeat_delta(ids, msg)
        if delta_at is not None:
            shown = ", ".join(ids) if ids else "none"
            out.append("RECALL: unchanged since %s: %s" % (delta_at, shown))
        elif lines:
            out.append("RECALL:")
            out.extend(line for _, line in lines)
            more = 'brain q "%s" \u00b7 ' % " ".join(terms[:3]) if terms else ""
            out.append(_cut("(%d facts, %d tok; more: %sbrain expand <id>)" % (len(lines), rused, more), 24))
        else:
            out.append("RECALL: no matching facts")
        for r in self._rejected_hits(msg):
            out.append("REJECTED BEFORE: %s %s -- %s" % (r["id"], r["what"][:80], r["why"][:80]))
        standing_hits = self._preview_standing(msg)
        block = standing.render_block(standing_hits)
        if block:
            out.append(block)
        low = " ".join(words(msg))
        if delta_at is None and len(lines) < 2 and any(c in low for c in PAST_CUES):
            out.append('HINT: no fact found -- search past conversations for "%s", then brain remember the answer.'
                       % " ".join(terms[:4]))
        ms = round((time.perf_counter() - t0) * 1000, 1)
        if not peek:
            self.log_ask(ir, tid, msg)
            self.log("turn", tid=tid, ir=ir, tok=rused, recall_ids=ids, ms=ms,
                     qhash=sha1(norm_key(msg))[:12], delta=delta_at is not None,
                     standing_ids=[h["id"] for h in standing_hits])
        return "\n".join(out), ids, rused

    def query(self, q, k=8, tokens=250, type_=None, tag=None, entity=None, history=False):
        from .recall import enforce_cap, fact_line
        rc = self.recaller()
        if (q or "").strip():
            ranked = [r for _, r in rc.rank(q, history=history, floor=False)[0]]
        else:
            statuses = ("active", "superseded", "done", "expired") if history else ("active",)
            ranked = [dict(r) for r in self.index().db.execute(
                "SELECT * FROM facts WHERE status IN (%s) ORDER BY created DESC" % ",".join("?" * len(statuses)),
                statuses)]
        out = []
        for r in ranked:
            if type_ and r["type"] != type_:
                continue
            if tag and tag not in json.loads(r["tags"] or "[]"):
                continue
            if entity and entity not in json.loads(r["entities"] or "[]"):
                continue
            out.append(r)
            if len(out) >= k:
                break
        lines, _ = enforce_cap([(r["id"], fact_line(r)) for r in out], tokens)
        return lines

    def expand(self, ids):
        facts = self.facts()
        drafts = self.drafts()
        out = []
        for fid in ids:
            if fid in drafts:
                out.append(json.dumps(drafts[fid], indent=1, ensure_ascii=False))
                continue
            f = self.get(fid, facts)
            if f.get("status") == "forgotten":
                out.append("FORGOTTEN (hidden from recall; kept for audit): %s" % f.get("why", ""))
            out.append(json.dumps(f, indent=1, ensure_ascii=False, sort_keys=True))
            seen, cur = {fid}, f
            while cur.get("supersedes") and cur["supersedes"] in facts and cur["supersedes"] not in seen:
                cur = facts[cur["supersedes"]]
                seen.add(cur["id"])
                out.append("  replaces %s (%s): %s" % (cur["id"], cur.get("status"), cur.get("summary")))
            cur = f
            while cur.get("superseded_by") and cur["superseded_by"] in facts and cur["superseded_by"] not in seen:
                cur = facts[cur["superseded_by"]]
                seen.add(cur["id"])
                out.append("  replaced by %s (%s): %s" % (cur["id"], cur.get("status"), cur.get("summary")))
            if f.get("body_path"):
                try:
                    body = (self.root / f["body_path"]).read_text(encoding="utf-8", errors="replace")
                    out.append("--- body ---\n" + body[:4000])
                except FileNotFoundError:
                    out.append("--- body missing: %s ---" % f["body_path"])
        self.log("expand", ids=list(ids))
        return "\n".join(out)
