"""Tier 1-3 trigger recall: alias triggers + FTS5 BM25 hybrid scorer + two-lane token packer."""
import json
import math
import re
import sqlite3
from datetime import datetime

from . import triggers as T
from .text import STOPWORDS, is_number, query_terms, singular, stem, tok, words

LANE_A_TYPES = ("rule", "decision", "preference")
LINE_CHARS = 170
PAST_CUES = ("last time", "i told you", "remember when", "we talked about", "you said", "did i say",
             "i mentioned", "you forgot")
_CLAUSE_SPLIT = re.compile(r"[?;!\n]|\.\s|,|\band\b|\balso\b|\bthen\b|\bplus\b", re.I)


def enforce_cap(items, cap):
    """Greedy knapsack: a line that does not fit is skipped and smaller later lines still get a chance."""
    out, used = [], 0
    for key, line in items:
        t = tok(line) + 1
        if used + t > cap:
            continue
        out.append((key, line))
        used += t
    return out, used


def fact_line(row):
    line = "[%s] %s" % (row["id"], row["summary"])
    return line if len(line) <= LINE_CHARS else line[: LINE_CHARS - 1].rstrip() + "\u2026"


def _age_days(value, now):
    try:
        dt = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return 365.0
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return max(0.0, (now - dt).total_seconds() / 86400.0)


class Recaller:
    def __init__(self, index, tmap, retention=None):
        self.db = index.db
        self.w = dict(T.DEFAULT_WEIGHTS)
        self.w.update(tmap.get("weights") or {})
        self.stop = STOPWORDS | {T.norm_alias(s) for s in tmap.get("stopwords") or []}
        self.topics = {tag: [T.norm_alias(x) for x in trig if T.norm_alias(x)]
                       for tag, trig in (tmap.get("topics") or {}).items()}
        amap = {}
        for alias, ent, boost in self.db.execute("SELECT alias, entity, boost FROM aliases"):
            if alias and alias not in self.stop:
                amap.setdefault(alias, []).append((ent, boost))
        self.aliases = sorted(amap.items(), key=lambda kv: (-len(kv[0]), kv[0]))
        self.retention = retention or {}
        self.now = datetime.now().astimezone()

    # -- Tier 2 ---------------------------------------------------------------
    def match_aliases(self, clean):
        """Longest-first word-boundary alias matching on the plain and singularised message."""
        work = " %s " % clean
        sing = " %s " % " ".join(singular(w) for w in clean.split())
        hits = {}
        for alias, ents in self.aliases:
            pat = " %s " % alias
            spat = " %s " % " ".join(singular(w) for w in alias.split())
            if pat in work or spat in sing:
                work = work.replace(pat, " | ")
                sing = sing.replace(spat, " | ")
                strength = 1.0 if len(ents) == 1 else 0.5
                for ent, boost in ents:
                    hits[ent] = max(hits.get(ent, 0.0), strength * boost)
        return hits

    # -- Tier 3 ---------------------------------------------------------------
    def _rank(self, ws, history=False):
        clean = " ".join(ws)
        hits = self.match_aliases(clean)
        by_fact = {}
        if hits:
            ents = list(hits)
            sql = "SELECT entity, id FROM entity_facts WHERE entity IN (%s)" % ",".join("?" * len(ents))
            for ent, fid in self.db.execute(sql, ents):
                by_fact[fid] = max(by_fact.get(fid, 0.0), hits[ent])
        terms = query_terms(ws, self.stop)
        wset = set(ws) | {singular(w) for w in ws}
        padded = " %s " % clean
        topic_tags = {tag for tag, trig in self.topics.items()
                      if any((t in wset) if " " not in t else (" %s " % t in padded) for t in trig)}
        fts_terms = list(terms) + [t for t in sorted(topic_tags) if t not in terms]
        bm = {}
        if fts_terms:
            query = " OR ".join('"%s"' % t.replace('"', "") for t in fts_terms)
            try:
                for fid, score in self.db.execute(
                        "SELECT id, bm25(facts_fts, 0.0, 1.0, 0.6, 0.6, 0.8) FROM facts_fts "
                        "WHERE facts_fts MATCH ? ORDER BY 2 LIMIT 40", (query,)):
                    bm[fid] = -score
            except sqlite3.OperationalError:
                pass
        cand = set(by_fact) | set(bm)
        if not cand:
            return {}
        rows = self.db.execute("SELECT * FROM facts WHERE id IN (%s)" % ",".join("?" * len(cand)),
                               list(cand)).fetchall()
        content = [stem(t) for t in terms if not is_number(t)]
        hi = max(bm.values()) if bm else 0.0
        lo = min(bm.values()) if bm else 0.0
        W = self.w
        out = {}
        for r in rows:
            status = r["status"]
            if status != "active" and not (history and status in ("superseded", "done", "expired")):
                continue
            fid = r["id"]
            a = by_fact.get(fid, 0.0)
            tags = json.loads(r["tags"] or "[]")
            ents = json.loads(r["entities"] or "[]")
            fwords = {stem(w) for w in words("%s %s %s" % (r["summary"], " ".join(tags),
                                                           " ".join(e.replace(":", " ") for e in ents)))}
            cov = (sum(1 for t in content if t in fwords) / len(content)) if content else 0.0
            tag_hit = bool(set(tags) & (wset | topic_tags))
            if a == 0.0 and cov == 0.0 and not tag_hit:
                continue  # number-only or stopword-only overlap is noise
            if fid in bm:
                b = (bm[fid] - lo) / (hi - lo) if hi > lo else 1.0
            else:
                b = 0.0
            pr = {1: 1.0, 2: 0.5, 3: 0.0}.get(r["priority"], 0.5)
            ret = 1.0 if r["pinned"] else self.retention.get(fid, 0.5)
            score = (W["alias"] * a + W["bm25"] * b + W["coverage"] * cov + W["tag"] * (1.0 if tag_hit else 0.0)
                     + W["recency"] * math.exp(-_age_days(r["created"], self.now) / 180.0)
                     + W["priority"] * pr + W["retention"] * ret)
            out[fid] = (score, dict(r))
        return out

    def _sorted(self, scored, floor=True):
        ranked = sorted(scored.values(), key=lambda x: (-x[0], x[1]["id"]))
        if not floor or not ranked:
            return ranked
        cut = self.w["floor_ratio"] * ranked[0][0]
        return [x for i, x in enumerate(ranked) if i < 3 or x[0] >= cut]

    def rank(self, msg, history=False, floor=True):
        """Return ([(score, row)], clause_count). Multi-clause messages are ranked per clause and interleaved."""
        ws = words(msg)
        full = self._sorted(self._rank(ws, history), floor)
        clauses = [words(c) for c in _CLAUSE_SPLIT.split(msg or "")]
        clauses = [c for c in clauses if query_terms(c, self.stop)][:6]
        if len(clauses) < 2:
            return full, max(1, len(clauses))
        lists = [full] + [self._sorted(self._rank(c, history), floor) for c in clauses]
        merged, seen = [], set()
        for i in range(max(len(x) for x in lists)):
            for lst in lists:
                if i < len(lst) and lst[i][1]["id"] not in seen:
                    seen.add(lst[i][1]["id"])
                    merged.append(lst[i])
        return merged, len(clauses)

    # -- packing --------------------------------------------------------------
    def pack(self, ranked, budget):
        """Lane A (owner's recent rules/decisions/preferences, <= owner_lane_tokens) first, then by score."""
        budget = max(0, int(budget))
        lane_cap = min(int(self.w.get("owner_lane_tokens", 80)), budget)
        lane_a = [r for _, r in ranked
                  if r["type"] in LANE_A_TYPES and _age_days(r["created"], self.now) <= 30]
        a, used = enforce_cap([(r["id"], fact_line(r)) for r in lane_a], lane_cap)
        taken = {k for k, _ in a}
        b, used_b = enforce_cap([(r["id"], fact_line(r)) for _, r in ranked if r["id"] not in taken], budget - used)
        return a + b, used + used_b

    def recall_ids(self, msg, budget=250):
        ranked, _ = self.rank(msg)
        lines, used = self.pack(ranked, budget)
        return [k for k, _ in lines], used
