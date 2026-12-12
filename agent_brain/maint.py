"""Maintenance: compact, doctor, backup/restore, stats, asks, cite, molt and harvest import."""
import gzip
import hashlib
import json
import math
import os
import shutil
import tarfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path, PurePosixPath

from . import guards as G
from . import store
from . import triggers as T
from .core import Brain, BrainError, age_days, live_root, norm_key, now_iso, parse_ts
from .text import BROAD_TAGS, tok

EVENT_DAYS = 90
EVENTS_MAX_BYTES = 5 * 1024 * 1024


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def default_backup_dir(brain):
    return brain.root.parent / ("%s-backups" % brain.root.name)


# -- backup / restore -------------------------------------------------------------------
def backup(brain, out_dir=None, verify=True, prune=True):
    brain.require()
    out = Path(out_dir).expanduser().resolve() if out_dir else default_backup_dir(brain)
    if out == brain.root or brain.root in out.parents:
        raise BrainError("the backup folder must be outside the brain folder")
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path, n = out / ("brain-%s.tgz" % stamp), 1
    while path.exists():
        path, n = out / ("brain-%s-%d.tgz" % (stamp, n)), n + 1
    tmp = out / (path.name + ".partial")

    def keep(ti):
        name = PurePosixPath(ti.name).name
        return None if name.endswith(".lock") or ".tmp." in name or ti.issym() else ti

    with tarfile.open(tmp, "w:gz") as tf:
        tf.add(str(brain.data), arcname="data", filter=keep)
        if brain.eval_dir.exists():
            tf.add(str(brain.eval_dir), arcname="eval", filter=keep)
    os.replace(tmp, path)
    digest = _sha256(path)
    store.atomic_write(str(path) + ".sha256", "%s  %s\n" % (digest, path.name))
    info = {"path": str(path), "bytes": path.stat().st_size, "sha256": digest}
    if verify:
        info["verify"] = verify_backup(brain, path)
    if prune:
        info["pruned"] = prune_backups(out)
    brain.log("backup", file=path.name)
    return info


def _check_member(m):
    p = PurePosixPath(m.name)
    if p.is_absolute() or ".." in p.parts or not p.parts or p.parts[0] not in ("data", "eval"):
        raise BrainError("unsafe path in backup: %s" % m.name, 3)
    if not (m.isfile() or m.isdir()):
        raise BrainError("unsupported member type in backup: %s" % m.name, 3)


def newest_backup(brain, out_dir=None):
    out = Path(out_dir).expanduser() if out_dir else default_backup_dir(brain)
    files = sorted(out.glob("brain-*.tgz")) if out.exists() else []
    return files[-1] if files else None


def verify_backup(brain, path):
    path = Path(path)
    shaf = Path(str(path) + ".sha256")
    if not path.exists():
        raise BrainError("backup not found: %s" % path, 3)
    if not shaf.exists():
        raise BrainError("missing checksum file %s" % shaf.name, 3)
    if shaf.read_text().split()[0] != _sha256(path):
        raise BrainError("checksum mismatch: %s is corrupt" % path.name, 3)
    rows = bad = 0
    latest = {}
    with tarfile.open(path, "r:gz") as tf:
        for m in tf.getmembers():
            _check_member(m)
        try:
            fh = tf.extractfile("data/facts.jsonl")
        except KeyError:
            raise BrainError("backup has no data/facts.jsonl", 3)
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                rows += 1
                latest[obj.get("id")] = obj
            except ValueError:
                bad += 1
    active = sum(1 for r in latest.values() if r.get("status") == "active")
    live = len(brain.active_facts()) if brain.is_initialised() else None
    return {"sha256": "ok", "rows": rows, "bad": bad, "active": active, "live_active": live}


def restore(brain, path, to=None, force=False):
    path = Path(path).expanduser().resolve()
    info = verify_backup(brain, path)
    target = Brain(Path(to) if to else brain.root, agent=brain.agent)
    target.check_writable()
    safety = None
    if target.data.exists() and any(target.data.iterdir()):
        if not force:
            raise BrainError("%s already has data; pass --force (a safety backup is taken first)" % target.root)
        safety = backup(target, verify=False, prune=False)["path"]
        target.close()
        shutil.rmtree(target.data)
        if target.eval_dir.exists():
            shutil.rmtree(target.eval_dir)
    target.root.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "r:gz") as tf:
        for m in tf.getmembers():
            _check_member(m)
            dest = target.root / m.name
            if m.isdir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tf.extractfile(m) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
    for d in (target.derived, target.scratch, target.archive, target.results_dir, target.bodies):
        d.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(target.db_path) + suffix)
        if p.exists():
            p.unlink()
    target.close()
    stats = target.index().rebuild()
    result = {"to": str(target.root), "facts": stats["facts"], "active": len(target.active_facts()),
              "backup_active": info["active"], "safety_backup": safety}
    target.close()
    return result


def prune_backups(out):
    """Keep the newest backup of each of the last 7 days, 4 ISO weeks and 6 months."""
    files = sorted(Path(out).glob("brain-*.tgz"), reverse=True)
    keep, days, weeks, months = set(), [], [], []
    for f in files:
        try:
            d = datetime.strptime(f.name[6:21], "%Y%m%d-%H%M%S").date()
        except ValueError:
            keep.add(f)
            continue
        wk, mo = tuple(d.isocalendar())[:2], (d.year, d.month)
        if d not in days and len(days) < 7:
            days.append(d)
            keep.add(f)
        if wk not in weeks and len(weeks) < 4:
            weeks.append(wk)
            keep.add(f)
        if mo not in months and len(months) < 6:
            months.append(mo)
            keep.add(f)
    removed = []
    for f in files:
        if f not in keep:
            f.unlink()
            Path(str(f) + ".sha256").unlink(missing_ok=True)
            removed.append(f.name)
    return removed


# -- compact ----------------------------------------------------------------------------
def compact(brain, dry=False):
    brain.require()
    facts = brain.facts()
    active = brain.active_facts(facts)
    today = date.today().isoformat()
    report = Counter()
    expired = [f for f in active if f.get("expires") and f["expires"] < today]
    groups = defaultdict(list)
    for f in active:
        groups[norm_key(f.get("summary", ""))].append(f)
    merges = []
    for grp in groups.values():
        if len(grp) > 1:
            grp.sort(key=lambda x: (x.get("created") or "", x["id"]))
            merges.extend((old, grp[-1]) for old in grp[:-1])
    events, _ = store.read_rows(brain.events_path)
    cutoff = datetime.now().astimezone() - timedelta(days=EVENT_DAYS)
    old_events = [e for e in events if (parse_ts(e.get("ts")) or cutoff) < cutoff]
    report.update(expired=len(expired), dup_merged=len(merges), events_archived=len(old_events),
                  long_summaries=sum(1 for f in active if len(f.get("summary", "")) > 160),
                  bad_tags=sum(1 for f in active if not f.get("tags") or set(f["tags"]) & BROAD_TAGS))
    if dry:
        return dict(report, dry=True)
    brain.check_writable()
    for f in expired:
        brain._update(f["id"], status="expired")
    for old, new in merges:
        brain._update(old["id"], status="superseded", superseded_by=new["id"])
    # retention: use-weighted forgetting curve; only reorders, never removes
    uses, last = Counter(), {}
    weights = {"turn": 0.2, "cite": 1.5, "expand": 1.0}
    for e in events:
        w = weights.get(e.get("ev"))
        if not w:
            continue
        for fid in (e.get("recall_ids") if e.get("ev") == "turn" else e.get("ids")) or []:
            uses[fid] += w
            last[fid] = max(last.get(fid, ""), e.get("ts") or "")
    retention = {}
    for f in brain.active_facts():
        if f.get("pinned") or f.get("type") == "rule" or (f.get("type") == "commitment"):
            retention[f["id"]] = 1.0
            continue
        d = age_days(last.get(f["id"]) or f.get("created"))
        s = min(3650.0, 14.0 * (1.6 ** uses[f["id"]]))
        retention[f["id"]] = round(math.exp(-d / s), 4)
    brain.derived.mkdir(parents=True, exist_ok=True)
    store.atomic_write_json(brain.derived / "retention.json", retention)
    # rotate old events into monthly gzip archives
    before = brain.events_path.stat().st_size if brain.events_path.exists() else 0
    if old_events:
        brain.archive.mkdir(parents=True, exist_ok=True)
        by_month = defaultdict(list)
        for e in old_events:
            by_month[(e.get("ts") or "")[:7].replace("-", "") or "unknown"].append(e)
        for month, rows in by_month.items():
            with gzip.open(brain.archive / ("events-%s.jsonl.gz" % month), "at", encoding="utf-8") as gz:
                gz.write("".join(store.dumps(r) + "\n" for r in rows))
        keep_ids = set(id(e) for e in old_events)
        store.rewrite_rows(brain.events_path, [e for e in events if id(e) not in keep_ids])
    after = brain.events_path.stat().st_size if brain.events_path.exists() else 0
    for old in sorted(brain.results_dir.glob("*.json"))[:-20] if brain.results_dir.exists() else []:
        old.unlink()
    idx = brain.index()
    if idx.active_count() != len(brain.active_facts()):
        idx.rebuild()
        report["reindexed"] = 1
    idx.db.execute("VACUUM")
    report["events_bytes_before"], report["events_bytes_after"] = before, after
    brain.log("compact")
    return dict(report)


# -- doctor ------------------------------------------------------------------------------
def _disk_pct(path):
    fake = os.environ.get("BRAIN_FAKE_DISK_PCT")
    st = os.statvfs(str(path))
    disk = float(fake) if fake else (100.0 * (1 - st.f_bavail / st.f_blocks) if st.f_blocks else 0.0)
    fake_i = os.environ.get("BRAIN_FAKE_INODE_PCT")
    inode = float(fake_i) if fake_i else (100.0 * (1 - st.f_favail / st.f_files) if st.f_files else 0.0)
    return disk, inode


def _largest(root, n=5):
    sizes = []
    for dirpath, _, files in os.walk(root):
        for name in files:
            p = os.path.join(dirpath, name)
            try:
                sizes.append((os.path.getsize(p), p))
            except OSError:
                pass
    sizes.sort(reverse=True)
    return ["%s (%d KB)" % (p, s // 1024) for s, p in sizes[:n]]


def doctor(brain, fix=False):
    checks = []

    def add(status, name, detail=""):
        checks.append({"status": status, "check": name, "detail": detail})

    import sqlite3
    try:
        sqlite3.connect(":memory:").execute("create virtual table t using fts5(x)")
        add("PASS", "fts5 available")
    except sqlite3.OperationalError:
        add("FAIL", "fts5 available", "this Python's SQLite lacks FTS5")
    if not brain.is_initialised():
        add("FAIL", "brain initialised", "run: brain init")
        return checks
    bad = sum(store.read_rows(p)[1] for p in (brain.facts_path, brain.events_path, brain.asks_path,
                                              brain.rejected_path, brain.drafts_path))
    add("PASS" if not bad else "FAIL", "every JSONL row parses", "%d torn/unparseable lines" % bad)
    facts = brain.facts()
    active = brain.active_facts(facts)
    idx = brain.index()
    if idx.active_count() == len(active):
        add("PASS", "index fresh", "%d active facts" % len(active))
    elif fix:
        idx.rebuild()
        add("PASS", "index fresh", "rebuilt by --fix")
    else:
        add("FAIL", "index fresh", "index %d vs files %d: run brain reindex" % (idx.active_count(), len(active)))
    gt = tok("GUARDS: " + " \u00b7 ".join(brain.guards()))
    add("PASS" if gt <= 40 else "FAIL", "guards <= 40 tokens", "%d tokens" % gt)
    broad = [f["id"] for f in active if not f.get("tags") or set(f["tags"]) & BROAD_TAGS]
    add("PASS" if not broad else "WARN", "no broad or missing tags", ", ".join(broad[:5]))
    secrets = [f["id"] for f in active if G.secret_reason(f.get("summary", ""))]
    add("PASS" if not secrets else "FAIL", "no secrets stored", ", ".join(secrets[:5]))
    test_rows = [f["id"] for f in facts.values() if f.get("test") or str(f.get("agent", "")).startswith("test")]
    is_live = brain.root == live_root().resolve()
    add("FAIL" if (test_rows and is_live) else "PASS", "no test rows in live data",
        "%d test rows%s" % (len(test_rows), "" if is_live else " (not the live brain)"))
    keys = Counter(norm_key(f.get("summary", "")) for f in active)
    dups = sum(n - 1 for n in keys.values() if n > 1)
    add("PASS" if not dups else "WARN", "no exact duplicates", "%d duplicates (brain compact merges them)" % dups)
    tmap = T.load(brain.triggers_path)
    used = {e for f in active for e in f.get("entities") or []}
    dangling = [e for e, s in tmap["entities"].items()
                if e not in used and not any(facts.get(x, {}).get("status") == "active" for x in s.get("facts") or [])]
    add("PASS" if not dangling else "WARN", "aliases point at active facts", ", ".join(dangling[:5]))
    nb = newest_backup(brain)
    if nb is None:
        add("WARN", "recent verified backup", "no backup yet: run brain backup")
    else:
        try:
            verify_backup(brain, nb)
            age = (datetime.now() - datetime.fromtimestamp(nb.stat().st_mtime)).days
            add("PASS" if age < 8 else "WARN", "recent verified backup", "%s, %d days old" % (nb.name, age))
        except BrainError as e:
            add("FAIL", "recent verified backup", str(e))
    disk, inode = _disk_pct(brain.root)
    worst = max(disk, inode)
    status = "FAIL" if worst >= 95 else "WARN" if worst >= 85 else "PASS"
    detail = "disk %.0f%%, inodes %.0f%% used" % (disk, inode)
    if status != "PASS":
        detail += "; largest brain files: " + "; ".join(_largest(brain.root)) + " (nothing was deleted)"
    add(status, "disk and inode headroom", detail)
    results = sorted(brain.results_dir.glob("*.json")) if brain.results_dir.exists() else []
    if not results:
        add("WARN", "recent test-recall >= 95%", "never run: brain test-recall")
    else:
        rep = json.loads(results[-1].read_text())
        age = (datetime.now() - datetime.fromtimestamp(results[-1].stat().st_mtime)).days
        gate = rep.get("recall5_holdout") if rep.get("recall5_holdout") is not None else rep.get("recall5_all")
        if not rep.get("pass"):
            add("FAIL", "recent test-recall >= 95%", "last run failed (Recall@5 %s)" % gate)
        else:
            add("PASS" if age < 8 else "WARN", "recent test-recall >= 95%",
                "Recall@5 %.1f%%, %d days old" % (100 * (gate or 0), age))
    size = brain.events_path.stat().st_size if brain.events_path.exists() else 0
    add("PASS" if size < EVENTS_MAX_BYTES else "WARN", "event log under 5 MB", "%d KB" % (size // 1024))
    overdue = [f"{d[1]['id']} {-d[0]}d" for d in brain.due_items(days=-8)]
    add("PASS" if not overdue else "WARN", "no commitments overdue > 7 days", ", ".join(overdue[:5]))
    leftovers = [p for d in (brain.data, brain.derived) if d.exists() for p in d.iterdir() if ".tmp." in p.name]
    if leftovers and fix:
        for p in leftovers:
            p.unlink()
        add("PASS", "no leftover temp files", "removed %d own temp files" % len(leftovers))
    else:
        add("PASS" if not leftovers else "WARN", "no leftover temp files", ", ".join(p.name for p in leftovers[:5]))
    return checks


# -- telemetry, asks, cites, molt -------------------------------------------------------
def _recent_events(brain, days):
    cutoff = datetime.now().astimezone() - timedelta(days=days)
    return [e for e in store.read_rows(brain.events_path)[0] if (parse_ts(e.get("ts")) or cutoff) >= cutoff]


def stats(brain, days=7):
    evs = _recent_events(brain, days)
    turns = [e for e in evs if e.get("ev") == "turn"]
    toks = sorted(e.get("tok", 0) for e in turns)
    cites = [e for e in evs if e.get("ev") == "cite"]
    cited = sum(len(e.get("ids") or []) for e in cites)
    nr = sum(len(e.get("not_recalled") or []) for e in cites)
    return {"days": days, "turns": len(turns), "tokens_mean": round(sum(toks) / len(toks), 1) if toks else 0,
            "tokens_p95": toks[max(0, math.ceil(0.95 * len(toks)) - 1)] if toks else 0,
            "ms_mean": round(sum(e.get("ms", 0) for e in turns) / len(turns), 1) if turns else 0,
            "remembered": sum(1 for e in evs if e.get("ev") == "remember"),
            "cites_per_turn": round(len(cites) / len(turns), 2) if turns else 0,
            "cited_not_recalled_rate": round(nr / cited, 3) if cited else 0,
            "misses_learned": sum(1 for e in evs if e.get("ev") == "miss"),
            "expands_per_turn": round(sum(1 for e in evs if e.get("ev") == "expand") / len(turns), 2) if turns else 0}


def asks_open(brain, days=14):
    cutoff = datetime.now().astimezone() - timedelta(days=days)
    asks = [a for a in store.read_rows(brain.asks_path)[0] if (parse_ts(a.get("ts")) or cutoff) >= cutoff]
    delivered = {e.get("tid") for e in store.read_rows(brain.events_path)[0] if e.get("ev") == "deliver"}
    sources = {str(f.get("source", "")) for f in brain.facts().values()}
    out = []
    for a in asks:
        tid = a.get("tid")
        if not tid or tid in delivered or ("chat:%s" % tid) in sources:
            continue
        out.append(a)
    return out


def deliver(brain, tid, evidence):
    if not (evidence or "").strip():
        raise BrainError("--evidence is required")
    brain.log("deliver", tid=tid, evidence=evidence.strip()[:200])


def cite(brain, ids, tid=None):
    facts = brain.facts()
    drafts = brain.drafts()
    unknown = [i for i in ids if i not in facts and i not in drafts]
    if unknown:
        raise BrainError("unknown id(s) cited: %s (never cite an id you did not see)" % ", ".join(unknown))
    recalled = set()
    for e in reversed(store.read_rows(brain.events_path)[0]):
        if e.get("ev") == "turn" and (tid is None or e.get("tid") == tid):
            recalled = set(e.get("recall_ids") or [])
            break
    expanded = {i for e in _recent_events(brain, 1) if e.get("ev") == "expand" for i in e.get("ids") or []}
    not_recalled = [i for i in ids if i not in recalled and i not in expanded]
    brain.log("cite", tid=tid, ids=list(ids), not_recalled=not_recalled)
    return not_recalled


def molt(brain):
    brain.require()
    brain.scratch.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M")
    path = brain.scratch / ("molt-%s.md" % stamp)
    asks = asks_open(brain)
    due = brain.due_items(days=7)
    recent = [f for f in brain.active_facts() if age_days(f.get("updated") or f.get("created")) <= 1]
    lines = ["# Handoff snapshot %s" % stamp, "", "## Open asks (%d)" % len(asks)]
    lines += ["- %s %s: %s" % (a.get("tid"), (a.get("ts") or "")[:10], a.get("text", "")[:120]) for a in asks]
    lines += ["", "## Due (%d)" % len(due)]
    lines += ["- %s %s %s" % (f["id"], d, f["summary"][:120]) for d, f in due]
    lines += ["", "## Saved in the last 24h (%d)" % len(recent)]
    lines += ["- [%s] %s" % (f["id"], f["summary"]) for f in recent[:40]]
    store.atomic_write(path, "\n".join(lines) + "\n")
    row = brain.draft("molt", str(path), summary="Handoff snapshot %s: %d open asks, %d due" % (stamp, len(asks), len(due)),
                      tags=["molt"])
    return row["id"], path, len(asks), len(due)


# -- Phase 0 harvest import -------------------------------------------------------------
def harvest_apply(brain, file, dry=False):
    rows, bad = store.read_rows(file)
    tally = Counter()
    review = []
    for r in rows:
        try:
            brain.remember(r.get("summary", ""), type=r.get("type", "note"), tags=r.get("tags") or [],
                           entities=r.get("entities") or [], priority=int(r.get("priority", 2)), due=r.get("due"),
                           expires=r.get("expires"), pin=bool(r.get("pinned")), source=r.get("source", "harvest"),
                           created=r.get("created"), dry_run=dry)
            tally["added"] += 1
        except BrainError as e:
            msg = str(e)
            kind = ("duplicate" if msg.startswith("DUPLICATE") else "conflict" if msg.startswith("CONFLICT")
                    else "near_duplicate" if msg.startswith("NEAR-DUPLICATE") else "secret" if "secret" in msg
                    else "invalid")
            tally[kind] += 1
            if kind in ("conflict", "near_duplicate", "invalid"):
                review.append("- %s\n  -> %s" % (r.get("summary", "")[:200], msg))
    sheet = None
    if review and not dry:
        brain.scratch.mkdir(parents=True, exist_ok=True)
        sheet = brain.scratch / ("harvest-review-%s.md" % date.today().isoformat())
        store.atomic_write(sheet, "# Harvest review: answer each item (keep, supersede, or drop)\n\n"
                           + "\n".join(review) + "\n")
    line = ("HARVEST%s: %d raw -> %d facts (%d dupes, %d conflicts + %d near-dupes for review, %d secrets refused, "
            "%d invalid, %d unparseable)" % (" (dry run)" if dry else "", len(rows), tally["added"], tally["duplicate"],
                                             tally["conflict"], tally["near_duplicate"], tally["secret"],
                                             tally["invalid"], bad))
    return line, sheet
