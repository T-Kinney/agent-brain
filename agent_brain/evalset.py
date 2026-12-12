"""Synthetic evaluation set and the Recall@5 benchmark (train/holdout split, token and latency gates)."""
import hashlib
import json
import math
import time
from collections import Counter
from datetime import datetime

from . import store
from . import triggers as T
from .text import STOPWORDS, is_number, query_terms, words

NEGATIVE_POOL = ["What's the weather tomorrow?", "Tell me a joke", "What is 17 times 23?",
                 "Translate hello into French", "Who won the game last night?", "How many ounces are in a cup?",
                 "Write a haiku about autumn", "What's the capital of Australia?"]
TEMPLATES = {
    "person": ["What do I know about {a} {k}?", "Remind me about {a}'s {k}"],
    "pet": ["What about {a} {k}?", "Remind me about {a}'s {k}"],
    "thing": ["Is the {a} {k} coming up?", "Anything on the {a} {k}?"],
    "place": ["What about the {a} {k}?", "Remind me about the {a} {k}"],
    "default": ["What did I say about {a} {k}?", "Remind me about {a} {k}"],
}
RECALL_TARGET = 0.95
LATENCY_TARGET_MS = 150.0
KEEP_RESULTS = 20


def _p95(values):
    if not values:
        return 0.0
    s = sorted(values)
    return s[max(0, math.ceil(0.95 * len(s)) - 1)]


def assign_splits(cases, holdout=0.3):
    keyed = sorted(cases, key=lambda c: hashlib.sha1(c["q"].encode("utf-8")).hexdigest())
    n = math.ceil(len(keyed) * holdout)
    for i, c in enumerate(keyed):
        c.setdefault("split", "holdout" if i < n else "train")
    return cases


def generate(brain, negatives=4):
    facts = [f for f in brain.active_facts() if f.get("type") != "draft"]
    df = Counter()
    for f in facts:
        df.update(set(words(f["summary"])))
    aliases = {}
    for alias, ent in brain.index().db.execute("SELECT alias, entity FROM aliases"):
        aliases.setdefault(ent, set()).add(alias)
    tmap = T.load(brain.triggers_path)
    stop = STOPWORDS | {T.norm_alias(s) for s in tmap.get("stopwords") or []}
    cases = []
    for f in sorted(facts, key=lambda x: x["id"]):
        content = [w for w in dict.fromkeys(words(f["summary"])) if w not in stop and not is_number(w) and len(w) > 2]
        ents = f.get("entities") or []
        if ents:
            ent = ents[0]
            al = sorted(aliases.get(ent, set()), key=lambda a: (len(a), a))
            if not al:
                continue
            alias_words = set(" ".join(al).split())
            kws = [w for w in content if w not in alias_words]
            if not kws:
                continue
            k = min(kws, key=lambda w: (df[w], -len(w), w))
            tmpls = TEMPLATES.get(ent.split(":")[0], TEMPLATES["default"])
            picks = [al[0]] + ([al[-1]] if len(al) > 1 else [])
            for i, a in enumerate(picks):
                cases.append({"q": tmpls[i % len(tmpls)].format(a=a, k=k), "expect": [f["id"]],
                              "kind": "alias" if i else "direct", "gen": True})
        elif len(content) >= 2:
            k1, k2 = sorted(content, key=lambda w: (df[w], -len(w), w))[:2]
            cases.append({"q": "What did I say about %s %s?" % (k1, k2), "expect": [f["id"]],
                          "kind": "direct", "gen": True})
    vocab = set(df)
    negs = [q for q in NEGATIVE_POOL if not (set(query_terms(words(q))) & vocab)][:negatives]
    cases.extend({"q": q, "expect": [], "kind": "negative", "gen": True} for q in negs)
    return assign_splits(cases)


def _resolve(expect, facts):
    out = []
    for fid in expect:
        seen = set()
        while fid in facts and facts[fid].get("status") == "superseded" and facts[fid].get("superseded_by") \
                and fid not in seen:
            seen.add(fid)
            fid = facts[fid]["superseded_by"]
        if fid in facts and facts[fid].get("status") == "active":
            out.append(fid)
        else:
            return None
    return out


def load_cases(brain, regenerate=True, save=True):
    """Hand-written and learned cases from eval/recall_cases.jsonl plus freshly generated synthetic cases."""
    rows = store.read_rows(brain.cases_path)[0]
    hand = [r for r in rows if not r.get("gen")]
    gen = generate(brain) if regenerate or not any(r.get("gen") for r in rows) else [r for r in rows if r.get("gen")]
    assign_splits(hand)
    if save:
        brain.eval_dir.mkdir(parents=True, exist_ok=True)
        store.rewrite_rows(brain.cases_path, hand + gen)
    facts = brain.facts()
    cases, dropped = [], 0
    for c in hand + gen:
        exp = _resolve(c.get("expect") or [], facts)
        if exp is None:
            dropped += 1
            continue
        cases.append(dict(c, expect=exp))
    return cases, dropped


def run(brain, cases, budget=250, weights=None, latency_target=LATENCY_TARGET_MS):
    rc = brain.recaller()
    if weights:
        rc.w.update(weights)
    results = []
    for c in cases:
        t0 = time.perf_counter()
        ranked, _ = rc.rank(c["q"])
        lines, used = rc.pack(ranked, budget)
        ms = (time.perf_counter() - t0) * 1000
        ids = [k for k, _ in lines]
        top = ids[:5]
        exp = c["expect"]
        if exp:
            hit = all(e in top for e in exp)
            ranks = [top.index(e) + 1 for e in exp if e in top]
            rr = 1.0 / min(ranks) if ranks else 0.0
            prec = (len(set(exp) & set(top)) / len(top)) if top else 0.0
        else:
            hit, rr, prec = not ids, None, None
        results.append({"q": c["q"], "kind": c.get("kind"), "split": c.get("split", "train"), "expect": exp,
                        "got": top, "hit": hit, "rr": rr, "prec": prec, "tok": used, "ms": round(ms, 2)})
    return summarize(results, budget, latency_target)


def summarize(results, budget, latency_target=LATENCY_TARGET_MS):
    def recall(split):
        pos = [r for r in results if r["expect"] and (split is None or r["split"] == split)]
        return (sum(r["hit"] for r in pos) / len(pos)) if pos else None, len(pos)
    tr, ntr = recall("train")
    ho, nho = recall("holdout")
    allr, nall = recall(None)
    pos = [r for r in results if r["expect"]]
    negs = [r for r in results if not r["expect"]]
    leaks = [r for r in negs if not r["hit"]]
    toks = [r["tok"] for r in results]
    mss = [r["ms"] for r in results]
    gate = ho if ho is not None else allr
    rep = {
        "cases": len(results), "train": ntr, "holdout": nho, "negatives": len(negs),
        "recall5_train": tr, "recall5_holdout": ho, "recall5_all": allr,
        "mrr": (sum(r["rr"] for r in pos) / len(pos)) if pos else None,
        "precision5": (sum(r["prec"] for r in pos) / len(pos)) if pos else None,
        "negative_leaks": len(leaks), "tokens_mean": (sum(toks) / len(toks)) if toks else 0,
        "tokens_p95": _p95(toks), "tokens_max": max(toks) if toks else 0,
        "over_cap": sum(1 for t in toks if t > budget), "cap": budget,
        "latency_p50_ms": sorted(mss)[len(mss) // 2] if mss else 0, "latency_p95_ms": _p95(mss),
        "misses": [{"q": r["q"], "kind": r["kind"], "split": r["split"], "expect": r["expect"], "got": r["got"]}
                   for r in results if not r["hit"]],
    }
    rep["pass"] = bool(gate is not None and gate >= RECALL_TARGET and rep["tokens_p95"] <= budget
                       and rep["over_cap"] == 0 and not leaks and rep["latency_p95_ms"] < latency_target)
    return rep


def save_result(brain, rep):
    brain.results_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    store.atomic_write_json(brain.results_dir / ("%s.json" % stamp), dict(rep, ts=stamp))
    files = sorted(brain.results_dir.glob("*.json"))
    for old in files[:-KEEP_RESULTS]:
        old.unlink()


def format_report(rep, version):
    def pct(x):
        return "n/a" if x is None else "%.1f%%" % (100 * x)
    lines = [
        "TEST-RECALL v%s cases=%d (train %d / holdout %d / negative %d)"
        % (version, rep["cases"], rep["train"], rep["holdout"], rep["negatives"]),
        "Recall@5   train %s  holdout %s   (target >= %d%%)" % (pct(rep["recall5_train"]), pct(rep["recall5_holdout"]),
                                                              int(RECALL_TARGET * 100)),
        "MRR        %s   precision@5 %s   negative-case leak %d/%d" % (
            "n/a" if rep["mrr"] is None else "%.2f" % rep["mrr"],
            "n/a" if rep["precision5"] is None else "%.2f" % rep["precision5"], rep["negative_leaks"], rep["negatives"]),
        "tokens     mean %.0f  p95 %d  max %d (cap %d)  over-cap %d" % (rep["tokens_mean"], rep["tokens_p95"],
                                                                      rep["tokens_max"], rep["cap"], rep["over_cap"]),
        "latency    p50 %.1f ms  p95 %.1f ms (target < %d ms)" % (rep["latency_p50_ms"], rep["latency_p95_ms"],
                                                                 int(LATENCY_TARGET_MS)),
    ]
    for m in rep["misses"][:8]:
        lines.append('miss: [%s/%s] "%s" -> expected %s, got %s' % (m["kind"], m["split"], m["q"][:60],
                                                                   ",".join(m["expect"]) or "nothing",
                                                                   ",".join(m["got"]) or "[]"))
    lines.append("RESULT %s" % ("PASS" if rep["pass"] else "FAIL"))
    return "\n".join(lines)


def tune(brain, cases, budget=250):
    """Small grid search on the TRAIN split only; the holdout is never used for tuning."""
    train = [c for c in cases if c.get("split") != "holdout"]
    best = None
    for alias in (2.0, 3.0, 4.0):
        for bm in (0.5, 1.0, 1.5):
            for floor in (0.5, 0.6, 0.7):
                w = {"alias": alias, "bm25": bm, "floor_ratio": floor}
                rep = run(brain, train, budget, w, latency_target=float("inf"))
                key = (rep["recall5_all"] or 0, -rep["negative_leaks"], -rep["tokens_mean"])
                if best is None or key > best[0]:
                    best = (key, w)
    tmap = T.load(brain.triggers_path)
    tmap["weights"].update(best[1])
    T.save(brain.triggers_path, tmap)
    return best[1], best[0][0]
