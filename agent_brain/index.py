"""Derived SQLite + FTS5 index. Never the source of truth: brain reindex rebuilds it from data/."""
import json
import os
import sqlite3
import time

from . import store
from . import triggers as T

SCHEMA_VERSION = "1"
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS facts(
  rid INTEGER PRIMARY KEY, id TEXT UNIQUE, status TEXT, type TEXT, priority INTEGER, created TEXT,
  updated TEXT, tags TEXT, entities TEXT, summary TEXT, due TEXT, expires TEXT, pinned INTEGER,
  source TEXT, body_path TEXT);
CREATE INDEX IF NOT EXISTS facts_due ON facts(status, due);
CREATE TABLE IF NOT EXISTS entity_facts(entity TEXT, id TEXT, PRIMARY KEY(entity, id));
CREATE TABLE IF NOT EXISTS aliases(alias TEXT, entity TEXT, boost REAL, PRIMARY KEY(alias, entity));
CREATE TABLE IF NOT EXISTS asks(ir TEXT PRIMARY KEY, tid TEXT, ts TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(
  id UNINDEXED, summary, tags, entities, aliases, tokenize='porter unicode61');
"""


def _entity_text(entities):
    return " ".join(e.replace(":", " ").replace("-", " ") for e in entities)


def draft_row(d):
    return {"id": d["id"], "status": d.get("status", "active"), "type": "draft", "priority": 2,
            "created": d.get("created"), "updated": d.get("created"), "tags": d.get("tags") or [],
            "entities": [], "summary": "%s: %s" % (d.get("topic", "draft"), d.get("summary", "")),
            "due": None, "expires": None, "pinned": False, "source": "draft", "body_path": d.get("path")}


class Index:
    def __init__(self, brain):
        self.b = brain
        brain.derived.mkdir(parents=True, exist_ok=True)
        fresh = not brain.db_path.exists()
        self.db = sqlite3.connect(str(brain.db_path), timeout=5, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            pass
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        if fresh or self.meta("schema") != SCHEMA_VERSION or self.meta("sig") != self.signature():
            self.rebuild()

    def close(self):
        try:
            self.db.close()
        except sqlite3.Error:
            pass

    # -- meta ---------------------------------------------------------------
    def meta(self, key):
        row = self.db.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return row[0] if row else None

    def _set_meta(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, str(value)))

    def signature(self):
        parts = []
        for p in (self.b.facts_path, self.b.drafts_path, self.b.triggers_path):
            try:
                st = os.stat(p)
                parts.append("%d:%d" % (st.st_size, st.st_mtime_ns if p == self.b.triggers_path else 0))
            except FileNotFoundError:
                parts.append("-")
        return "|".join(parts)

    # -- build ----------------------------------------------------------------
    def rebuild(self):
        t0 = time.perf_counter()
        b = self.b
        facts = b.facts()
        drafts = store.latest(store.read_rows(b.drafts_path)[0])
        asks = store.read_rows(b.asks_path)[0]
        tmap = T.load(b.triggers_path)
        entities = set()
        for f in facts.values():
            entities.update(f.get("entities") or [])
        arows = T.alias_rows(tmap, entities)
        amap = {}
        for (alias, ent) in arows:
            amap.setdefault(ent, []).append(alias)
        db = self.db
        db.execute("BEGIN IMMEDIATE")
        try:
            for table in ("facts", "entity_facts", "aliases", "asks", "facts_fts"):
                db.execute("DELETE FROM %s" % table)
            db.executemany("INSERT OR REPLACE INTO aliases VALUES (?,?,?)",
                           [(a, e, boost) for (a, e), boost in arows.items()])
            for f in facts.values():
                self._insert(f, amap)
            for ent, fid in T.explicit_facts(tmap):
                db.execute("INSERT OR IGNORE INTO entity_facts VALUES (?,?)", (ent, fid))
            for d in drafts.values():
                self._insert(draft_row(d), amap)
            db.executemany("INSERT OR IGNORE INTO asks VALUES (?,?,?)",
                           [(a["ir"], a.get("tid"), a.get("ts")) for a in asks if a.get("ir")])
            self._set_meta("schema", SCHEMA_VERSION)
            self._set_meta("sig", self.signature())
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        return {"facts": len(facts), "drafts": len(drafts), "aliases": len(arows),
                "ms": round((time.perf_counter() - t0) * 1000, 1)}

    def _insert(self, row, amap):
        db = self.db
        fid = row["id"]
        ents = row.get("entities") or []
        tags = row.get("tags") or []
        old = db.execute("SELECT rid FROM facts WHERE id=?", (fid,)).fetchone()
        values = (fid, row.get("status"), row.get("type"), int(row.get("priority") or 2), row.get("created"),
                  row.get("updated"), json.dumps(tags), json.dumps(ents), row.get("summary", ""), row.get("due"),
                  row.get("expires"), 1 if row.get("pinned") else 0, row.get("source"), row.get("body_path"))
        cols = "id,status,type,priority,created,updated,tags,entities,summary,due,expires,pinned,source,body_path"
        if old:
            rid = old[0]
            db.execute("DELETE FROM facts WHERE rid=?", (rid,))
            db.execute("DELETE FROM facts_fts WHERE rowid=?", (rid,))
            db.execute("INSERT INTO facts(rid,%s) VALUES (?%s)" % (cols, ",?" * 14), (rid,) + values)
        else:
            rid = db.execute("INSERT INTO facts(%s) VALUES (%s)" % (cols, ",".join("?" * 14)), values).lastrowid
        db.execute("DELETE FROM entity_facts WHERE id=? AND entity NOT IN (%s)" % ",".join("?" * len(ents))
                   if ents else "DELETE FROM entity_facts WHERE id=? AND 0", (fid, *ents))
        for e in ents:
            db.execute("INSERT OR IGNORE INTO entity_facts VALUES (?,?)", (e, fid))
        aliases = " ".join(a for e in ents for a in amap.get(e, ()))
        db.execute("INSERT INTO facts_fts(rowid,id,summary,tags,entities,aliases) VALUES (?,?,?,?,?,?)",
                   (rid, fid, row.get("summary", ""), " ".join(tags), _entity_text(ents), aliases))

    def upsert(self, row):
        """Incremental update after a verified write; new entities get their default alias at once."""
        db = self.db
        ents = row.get("entities") or []
        db.execute("BEGIN IMMEDIATE")
        try:
            for e in ents:
                for a in T.default_aliases(e):
                    db.execute("INSERT OR IGNORE INTO aliases VALUES (?,?,1.0)", (a, e))
            amap = {e: [r[0] for r in db.execute("SELECT alias FROM aliases WHERE entity=?", (e,))] for e in ents}
            self._insert(row, amap)
            self._set_meta("sig", self.signature())
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise

    def remove(self, fid):
        db = self.db
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT rid FROM facts WHERE id=?", (fid,)).fetchone()
        if old:
            db.execute("DELETE FROM facts WHERE rid=?", (old[0],))
            db.execute("DELETE FROM facts_fts WHERE rowid=?", (old[0],))
        db.execute("DELETE FROM entity_facts WHERE id=?", (fid,))
        self._set_meta("sig", self.signature())
        db.execute("COMMIT")

    # -- reads ------------------------------------------------------------------
    def has(self, fid):
        return self.db.execute("SELECT 1 FROM facts WHERE id=?", (fid,)).fetchone() is not None

    def active_count(self):
        return self.db.execute("SELECT count(*) FROM facts WHERE status='active' AND type!='draft'").fetchone()[0]

    def ask_seen(self, ir):
        return self.db.execute("SELECT 1 FROM asks WHERE ir=?", (ir,)).fetchone() is not None

    def mark_ask(self, ir, tid, ts):
        self.db.execute("INSERT OR IGNORE INTO asks VALUES (?,?,?)", (ir, tid, ts))
