"""Command line interface: brain <command> ..."""
import argparse
import json
import os
import sys

from .core import TYPES, Brain, BrainError, due_label

USAGE = """usage: brain <command> [options]
  start of turn:  brain turn "<owner message>" --tid <turn id>
  save:           brain remember "<key info first>" --type preference --tags coffee --entities person:sam
  find:           brain q "<words>"  |  brain expand <id>  |  brain due
  fleet rules:    brain standing-check | brain preflight --action <action> | brain fleet-check
  health:         brain test-recall  |  brain doctor  |  brain backup
  every command:  brain help"""

COMMANDS = ("init turn recall remember q expand supersede forget done redate due guard reject draft asks deliver "
            "cite harvest train-triggers test-recall miss compact molt doctor backup restore reindex stats "
            "standing standing-check hard preflight fleet-check").split()


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write("FAILED: %s\n%s\n" % (message, USAGE))
        raise SystemExit(2)


def _csv(value):
    return [x.strip() for x in (value or "").split(",") if x.strip()]


def _common():
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--dir", default=argparse.SUPPRESS, help="brain root (default: $BRAIN_DIR or ~/agent-brain)")
    p.add_argument("--agent", default=argparse.SUPPRESS, help="agent tag for writes (default: $BRAIN_AGENT or main)")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="machine-readable output")
    return p


def _fact_opts(sp, inherit=False):
    sp.add_argument("--type", choices=TYPES, default=None if inherit else "note")
    sp.add_argument("--tags", default=None, help="1-4 narrow tags, comma separated")
    sp.add_argument("--entities", default=None, help="kind:slug list, e.g. person:maria,thing:blue-pickup")
    sp.add_argument("--priority", type=int, choices=(1, 2, 3), default=None if inherit else 2)
    sp.add_argument("--due", default=None)
    sp.add_argument("--expires", default=None)
    sp.add_argument("--body", default=None, help="markdown file with long detail (shown by expand)")
    sp.add_argument("--pin", action="store_true")
    sp.add_argument("--source", default="cli")


def _emit(ns, data, text):
    if getattr(ns, "json", False):
        print(json.dumps(data, ensure_ascii=False, indent=1, default=str))
    else:
        print(text)


# -- handlers --------------------------------------------------------------------------
def c_init(b, ns):
    created = b.init(allow_unsafe=ns.allow_unsafe)
    if ns.link:
        bin_dir = os.path.expanduser("~/.local/bin")
        os.makedirs(bin_dir, exist_ok=True)
        launcher = os.path.join(bin_dir, "brain")
        if not os.path.exists(launcher):
            with open(launcher, "w") as fh:
                fh.write("#!/bin/sh\nPYTHONPATH=%s exec %s -m agent_brain \"$@\"\n"
                         % (os.path.dirname(os.path.dirname(os.path.abspath(__file__))), sys.executable))
            os.chmod(launcher, 0o755)
    _emit(ns, {"root": str(b.root), "created": created},
          "INIT OK %s (fts5 yes, python %d.%d; created: %s)" % (b.root, sys.version_info[0], sys.version_info[1],
                                                               ", ".join(created) or "nothing new"))


def c_turn(b, ns):
    text, ids, used = b.turn(ns.message, tid=ns.tid, max_tokens=ns.max_tokens, deep=ns.deep, peek=ns.peek,
                             history=ns.history, profile=ns.profile)
    _emit(ns, {"text": text, "ids": ids, "tokens": used}, text)


def c_recall(b, ns):
    rc = b.recaller()
    ranked, _ = rc.rank(ns.message, history=ns.history)
    lines, used = rc.pack(ranked, ns.max_tokens)
    _emit(ns, {"ids": [k for k, _ in lines], "tokens": used},
          "\n".join(l for _, l in lines) or "RECALL: no matching facts")


def _standing_text(hits):
    from .standing import render_block
    return render_block(hits)


def c_remember(b, ns):
    try:
        row = b.remember(" ".join(ns.summary), type=ns.type, tags=_csv(ns.tags), entities=_csv(ns.entities),
                         priority=ns.priority, due=ns.due, expires=ns.expires, pin=ns.pin, force=ns.force,
                         source=ns.source, body=ns.body)
    except BrainError:
        # The preview ran before the write. Surface it even when the save is refused,
        # so a duplicate note cannot hide a standing rule.
        block = _standing_text(getattr(b, "last_standing", []))
        if block and not getattr(ns, "json", False):
            print(block)
        raise
    ent = (row["entities"] or [None])[0]
    hits = getattr(b, "last_standing", [])
    block = _standing_text(hits)
    payload = dict(row)
    payload["standing"] = hits
    text = "REMEMBERED %s -> %s%s" % (row["id"], b.facts_path, " (entity %s)" % ent if ent else "")
    if block:
        text = block + "\n" + text
    _emit(ns, payload, text)


def c_q(b, ns):
    lines = b.query(" ".join(ns.query), k=ns.k, tokens=ns.tokens, type_=ns.type, tag=ns.tag, entity=ns.entity,
                    history=ns.history)
    _emit(ns, [{"id": k, "line": l} for k, l in lines], "\n".join(l for _, l in lines) or "no matching facts")


def c_expand(b, ns):
    print(b.expand(ns.ids))


def c_supersede(b, ns):
    new = b.supersede(ns.id, " ".join(ns.summary), type=ns.type, tags=_csv(ns.tags), entities=_csv(ns.entities),
                      priority=ns.priority, due=ns.due, expires=ns.expires, pin=ns.pin, source=ns.source, body=ns.body)
    _emit(ns, new, "SUPERSEDED %s -> REMEMBERED %s" % (ns.id, new["id"]))


def c_forget(b, ns):
    word = b.forget(ns.id, ns.why, purge=ns.purge)
    print("%s %s" % (word, ns.id))


def c_done(b, ns):
    b.done(ns.id, ns.evidence)
    print("DONE %s" % ns.id)


def c_redate(b, ns):
    b.redate(ns.id, ns.date, ns.why)
    print("REDATED %s -> %s" % (ns.id, ns.date))


def c_due(b, ns):
    items = b.due_items(days=ns.days)[:8]
    _emit(ns, [{"id": f["id"], "due": f["due"], "delta": d, "summary": f["summary"]} for d, f in items],
          "\n".join("%s %s %s" % (f["id"], due_label(d), f["summary"][:100]) for d, f in items) or "nothing due")


def c_guard(b, ns):
    if ns.action == "add":
        b.add_guard(" ".join(ns.text))
    elif ns.action == "rm":
        b.remove_guard(int(ns.text[0]) if ns.text else 0)
    items = b.guards()
    _emit(ns, items, "\n".join("%d. %s" % (i + 1, g) for i, g in enumerate(items)) or "no guards")


def c_reject(b, ns):
    row = b.reject(" ".join(ns.what), ns.why, keywords=_csv(ns.keywords))
    _emit(ns, row, "REJECTED %s (keywords: %s)" % (row["id"], ", ".join(row["keywords"])))


def c_draft(b, ns):
    row = b.draft(ns.topic, ns.file, summary=ns.summary, tags=_csv(ns.tags))
    _emit(ns, row, "DRAFTED %s %s" % (row["id"], row["path"]))


def c_asks(b, ns):
    from .maint import asks_open
    rows = asks_open(b, days=ns.days)
    _emit(ns, rows, "\n".join('%s %s "%s"' % (a.get("tid"), (a.get("ts") or "")[:10], a.get("text", "")[:80])
                              for a in rows) or "no open asks")


def c_deliver(b, ns):
    from .maint import deliver
    deliver(b, ns.tid, ns.evidence)
    print("DELIVERED %s" % ns.tid)


def c_cite(b, ns):
    from .maint import cite
    nr = cite(b, ns.ids, tid=ns.tid)
    print("CITED %d%s" % (len(ns.ids), " (not recalled this turn: %s)" % ", ".join(nr) if nr else ""))


def c_harvest(b, ns):
    from .maint import harvest_apply
    if ns.step != "apply":
        print("harvest %s is done by the assistant itself (see SPEC.md section 6): write candidate facts as JSONL "
              "rows {summary,type,tags,entities,created,source} and run: brain harvest apply <file.jsonl>" % ns.step)
        return 0
    if not ns.file:
        raise BrainError("brain harvest apply <file.jsonl>")
    line, sheet = harvest_apply(b, ns.file, dry=ns.dry)
    print(line + ("\nreview sheet: %s" % sheet if sheet else ""))


def c_train(b, ns):
    from . import train
    if ns.from_misses:
        rows = train.misses_report(b)
        print("\n".join("%s cited %dx without being recalled -> add the owner's phrasing: brain miss \"<words>\" "
                        "--expected %s" % (fid, n, fid) for fid, n in rows) or "no citation misses logged")
        return 0
    proposed, st = train.mine(b)
    msg = ("PROPOSED +%d aliases (%d new entities), %d ambiguous, %d demoted, %d topics -> %s"
           % (st["aliases_added"], st["new_entities"], len(st["ambiguous"]), len(st["demoted"]), st["topics"],
              b.data / "triggers.proposed.json"))
    if ns.apply and not ns.dry:
        version = train.apply(b, proposed)
        msg += "\nAPPLIED triggers.json v%d" % version
    _emit(ns, st, msg)


def c_test_recall(b, ns):
    from . import evalset, triggers
    cases, dropped = evalset.load_cases(b)
    if ns.split:
        cases = [c for c in cases if c.get("split") == ns.split]
    if ns.tune:
        w, score = evalset.tune(b, cases, ns.max_tokens)
        print("TUNED weights %s (train Recall@5 %.1f%%)" % (json.dumps(w), 100 * score))
    budget_ms = float(os.environ.get("BRAIN_LATENCY_BUDGET_MS", evalset.LATENCY_TARGET_MS))
    rep = evalset.run(b, cases, ns.max_tokens, latency_target=budget_ms)
    rep["dropped_cases"] = dropped
    evalset.save_result(b, rep)
    version = triggers.load(b.triggers_path).get("version", 0)
    _emit(ns, rep, evalset.format_report(rep, version))
    return 0 if rep["pass"] else 3


def c_miss(b, ns):
    from .train import miss
    phrase, ent, n = miss(b, " ".join(ns.words), ns.expected, alias=ns.alias)
    print('LEARNED alias "%s" -> %s (case #%d)' % (phrase, ent, n))


def c_compact(b, ns):
    from .maint import compact
    rep = compact(b, dry=ns.dry)
    _emit(ns, rep, "COMPACT %s: %s" % ("dry run" if ns.dry else "ok",
                                      ", ".join("%s %s" % (k, v) for k, v in sorted(rep.items()) if k != "dry")))


def c_molt(b, ns):
    from .maint import molt
    did, path, na, nd = molt(b)
    print("MOLT %s %s (open asks %d, due %d)" % (did, path, na, nd))


def c_doctor(b, ns):
    from .maint import doctor
    checks = doctor(b, fix=ns.fix)
    failed = [c for c in checks if c["status"] == "FAIL"]
    warned = [c for c in checks if c["status"] == "WARN"]
    text = "\n".join("%s %s%s" % (c["status"], c["check"], (" -- " + c["detail"]) if c["detail"] else "")
                     for c in checks)
    text += "\nDOCTOR %s" % ("PASS %d/%d" % (len(checks) - len(failed), len(checks)) if not failed
                             else "FAIL (%d failed, %d warnings)" % (len(failed), len(warned)))
    _emit(ns, checks, text)
    return 3 if failed else 0


def c_backup(b, ns):
    from . import maint
    if ns.restore:
        return c_restore(b, argparse.Namespace(file=ns.restore, to=ns.to, force=ns.force, json=getattr(ns, "json", False)))
    if ns.verify_only:
        target = ns.verify_only if ns.verify_only != "latest" else maint.newest_backup(b, ns.out)
        if not target:
            raise BrainError("no backup found", 3)
        info = maint.verify_backup(b, target)
        _emit(ns, info, "VERIFY OK %s rows=%d active=%d live=%s" % (target, info["rows"], info["active"],
                                                                    info["live_active"]))
        return 0
    info = maint.backup(b, out_dir=ns.out)
    _emit(ns, info, "BACKUP OK %s %.1fKB sha256 %s%s" % (info["path"], info["bytes"] / 1024, info["sha256"][:12],
                                                         " (verified)" if info.get("verify") else ""))


def c_restore(b, ns):
    from .maint import restore
    res = restore(b, ns.file, to=ns.to, force=ns.force)
    _emit(ns, res, "RESTORE OK %s facts=%d active=%d%s" % (res["to"], res["facts"], res["active"],
                                                           " (safety backup %s)" % res["safety_backup"]
                                                           if res["safety_backup"] else ""))


def c_reindex(b, ns):
    st = b.index().rebuild()
    print("REINDEX %d facts, %d drafts, %d aliases, %s ms" % (st["facts"], st["drafts"], st["aliases"], st["ms"]))


def c_stats(b, ns):
    from .maint import stats
    st = stats(b, days=ns.days)
    _emit(ns, st, "  ".join("%s=%s" % kv for kv in st.items()))


def c_standing(b, ns):
    from . import standing
    b.require()
    if ns.action == "add":
        rule = standing.add_rule(b.standing_path, " ".join(ns.text), rule_id=ns.id, handles=_csv(ns.handles),
                                 aliases=_csv(ns.aliases), keywords=_csv(ns.keywords), agents=_csv(ns.agents),
                                 pinned=ns.pin)
        _emit(ns, rule, "STANDING %s" % rule["id"])
        return 0
    if ns.action == "rm":
        if not ns.text:
            raise BrainError("brain standing rm <id>")
        standing.remove_rule(b.standing_path, ns.text[0])
        print("REMOVED %s" % ns.text[0])
        return 0
    doc = standing.load(b.standing_path)
    if doc.get("_error"):
        raise BrainError("standing_rules.json: %s" % doc["_error"])
    rules = doc.get("rules") or []
    lines = ["%s %s" % (r.get("id"), " ".join(str(r.get("text") or "").split())[:120]) for r in rules]
    _emit(ns, rules, "\n".join(lines) or "no standing rules")


def c_standing_check(b, ns):
    from . import standing
    from .flags import off
    b.require()
    doc = standing.load(b.standing_path)
    if ns.query or ns.handle or ns.expect:
        probes = [{"id": "cli", "query": ns.query or "", "handle": ns.handle,
                   "expect": _csv(ns.expect), "agent": b.agent}]
        if not probes[0]["expect"]:
            hits = standing.match_text(b.standing_path, ns.query or "", agent=b.agent, handle=ns.handle,
                                       honor_flag=False)
            note = " (injection off: BRAIN_NO_STANDING=1)" if off("STANDING") else ""
            text = standing.render_block(hits) or "STANDING: no matching rules"
            _emit(ns, {"hits": hits, "injection_off": off("STANDING")}, text + note)
            return 0 if hits else 3
    elif ns.probe:
        probes = [p for p in doc.get("probes") or [] if p.get("id") == ns.probe]
        if not probes:
            raise BrainError("no standing probe %s" % ns.probe)
    else:
        probes = list(doc.get("probes") or [])
        if not probes:
            raise BrainError("no sample query and no probes in standing_rules.json")
    results = standing.run_probes(b.standing_path, probes, agent=b.agent)
    bad = [r for r in results if not r.get("ok")]
    lines = []
    for r in results:
        if r.get("ok"):
            lines.append("PASS probe %s -> %s" % (r["id"], ", ".join(r.get("got") or [])))
        else:
            lines.append("FAIL probe %s: %s" % (r["id"], r.get("detail") or "did not fire"))
    if off("STANDING"):
        lines.append("NOTE injection off (BRAIN_NO_STANDING=1); probes still evaluate the registry")
    lines.append("STANDING-CHECK %s" % ("PASS" if not bad else "FAIL"))
    _emit(ns, results, "\n".join(lines))
    return 0 if not bad else 3


def c_hard(b, ns):
    from . import hardrules
    b.require()
    if ns.action == "add":
        rule = hardrules.add_rule(b.hard_rules_path, " ".join(ns.text), ns.id, actions=_csv(ns.actions),
                                  allow_transport=_csv(ns.allow_transport), deny_transport=_csv(ns.deny_transport),
                                  require_attachment=ns.require_attachment, allow_agents=_csv(ns.agents))
        _emit(ns, rule, "HARD %s" % rule["id"])
        return 0
    if ns.action == "rm":
        if not ns.text:
            raise BrainError("brain hard rm <id>")
        hardrules.remove_rule(b.hard_rules_path, ns.text[0])
        print("REMOVED %s" % ns.text[0])
        return 0
    doc = hardrules.load(b.hard_rules_path)
    if doc.get("_error"):
        raise BrainError("hard_rules.json: %s" % doc["_error"])
    rules = doc.get("rules") or []
    lines = ["%s %s" % (r.get("id"), r.get("summary") or "") for r in rules]
    _emit(ns, rules, "\n".join(lines) or "no hard rules")


def c_preflight(b, ns):
    from . import hardrules
    b.require()
    ctx = {"action": ns.action, "transport": ns.transport or "", "channel": ns.channel or "",
           "attachment": ns.attachment or ns.file or "", "message": ns.message or ""}
    for item in ns.set or []:
        if "=" not in item:
            raise BrainError("--set expects key=value, got '%s'" % item)
        key, value = item.split("=", 1)
        ctx[key.strip()] = value
    result = hardrules.evaluate(b.hard_rules_path, ns.action, ctx, agent=b.agent)
    if result.get("skipped"):
        print("PREFLIGHT skipped (BRAIN_NO_PREFLIGHT=1)")
        return 0
    if result["ok"]:
        _emit(ns, result, "PREFLIGHT OK action=%s checked=%d" % (ns.action, result["checked"]))
        return 0
    for violation in result["violations"]:
        print("FAILED: %s: %s" % (violation["id"], violation["reason"]), file=sys.stderr)
    return 2


def c_fleet(b, ns):
    from . import fleet
    b.require()
    result = fleet.check(b, days=ns.days, target=ns.target)
    _emit(ns, result, fleet.format_report(result))
    return 0 if result.get("ok") else 3


# -- parser ----------------------------------------------------------------------------------
def build_parser():
    common = _common()
    p = _Parser(prog="brain", parents=[common], description="Agent Brain: local memory + trigger recall.")
    sub = p.add_subparsers(dest="cmd", metavar="<command>", parser_class=_Parser)

    def cmd(name, fn, help_, aliases=()):
        sp = sub.add_parser(name, parents=[common], help=help_, aliases=list(aliases))
        sp.set_defaults(func=fn)
        return sp

    sp = cmd("init", c_init, "create the brain folders, files and index")
    sp.add_argument("--allow-unsafe", action="store_true")
    sp.add_argument("--link", action="store_true", help="install a launcher at ~/.local/bin/brain")
    sp = cmd("turn", c_turn, "THE start-of-turn call: guards + due + recall")
    sp.add_argument("message")
    sp.add_argument("--tid", default=None)
    sp.add_argument("--max-tokens", type=int, default=250)
    sp.add_argument("--deep", action="store_true")
    sp.add_argument("--peek", action="store_true")
    sp.add_argument("--history", action="store_true")
    sp.add_argument("--profile", action="store_true")
    sp = cmd("recall", c_recall, "recall block only (no logging)")
    sp.add_argument("message")
    sp.add_argument("--max-tokens", type=int, default=250)
    sp.add_argument("--history", action="store_true")
    sp = cmd("remember", c_remember, "save one fact (recalls standing rules first)",
             aliases=("note", "save", "add", "record", "write", "capture"))
    sp.add_argument("summary", nargs="+")
    _fact_opts(sp)
    sp.add_argument("--force", action="store_true", help="keep a near-duplicate")
    sp = cmd("q", c_q, "search facts", aliases=("search",))
    sp.add_argument("query", nargs="*")
    sp.add_argument("-k", type=int, default=8)
    sp.add_argument("--tokens", type=int, default=250)
    sp.add_argument("--type", default=None)
    sp.add_argument("--tag", default=None)
    sp.add_argument("--entity", default=None)
    sp.add_argument("--history", action="store_true")
    sp = cmd("expand", c_expand, "full fact, body and history chain")
    sp.add_argument("ids", nargs="+")
    sp = cmd("supersede", c_supersede, "replace a fact, keeping history")
    sp.add_argument("id")
    sp.add_argument("summary", nargs="+")
    _fact_opts(sp, inherit=True)
    sp = cmd("forget", c_forget, "hide a fact from recall (or --purge it)")
    sp.add_argument("id")
    sp.add_argument("--why", required=True)
    sp.add_argument("--purge", action="store_true")
    sp = cmd("done", c_done, "close a commitment")
    sp.add_argument("id")
    sp.add_argument("--evidence", required=True)
    sp = cmd("redate", c_redate, "move a commitment's due date")
    sp.add_argument("id")
    sp.add_argument("date")
    sp.add_argument("--why", required=True)
    sp = cmd("due", c_due, "overdue, today and the next N days")
    sp.add_argument("--days", type=int, default=7)
    sp = cmd("guard", c_guard, "list/add/rm Tier 1 standing guards")
    sp.add_argument("action", nargs="?", choices=("list", "add", "rm"), default="list")
    sp.add_argument("text", nargs="*")
    sp = cmd("reject", c_reject, "add to the tried-and-rejected registry")
    sp.add_argument("what", nargs="+")
    sp.add_argument("--why", required=True)
    sp.add_argument("--keywords", default=None)
    sp = cmd("draft", c_draft, "index a deliverable file")
    sp.add_argument("topic")
    sp.add_argument("file")
    sp.add_argument("--summary", default=None)
    sp.add_argument("--tags", default=None)
    sp = cmd("asks", c_asks, "owner requests with no recorded delivery")
    sp.add_argument("--open", action="store_true", default=True)
    sp.add_argument("--days", type=int, default=14)
    sp = cmd("deliver", c_deliver, "record delivery evidence for a turn id")
    sp.add_argument("tid")
    sp.add_argument("--evidence", required=True)
    sp = cmd("cite", c_cite, "log the ids a reply cited (citation audit)")
    sp.add_argument("ids", nargs="+")
    sp.add_argument("--tid", default=None)
    sp = cmd("harvest", c_harvest, "Phase 0 import: brain harvest apply <file.jsonl>")
    sp.add_argument("step", choices=("collect", "normalize", "review", "apply"))
    sp.add_argument("file", nargs="?")
    sp.add_argument("--dry", action="store_true")
    sp = cmd("train-triggers", c_train, "mine aliases/topics from your facts")
    sp.add_argument("--apply", action="store_true")
    sp.add_argument("--dry", action="store_true")
    sp.add_argument("--from-misses", action="store_true")
    sp = cmd("test-recall", c_test_recall, "Recall@5 benchmark with train/holdout split")
    sp.add_argument("--split", choices=("train", "holdout"), default=None)
    sp.add_argument("--tune", action="store_true")
    sp.add_argument("--max-tokens", type=int, default=250)
    sp = cmd("miss", c_miss, "learn from a missed recall")
    sp.add_argument("words", nargs="+")
    sp.add_argument("--expected", required=True)
    sp.add_argument("--alias", default=None)
    sp = cmd("compact", c_compact, "weekly maintenance (expire, merge, rotate, VACUUM)")
    sp.add_argument("--dry", action="store_true")
    cmd("molt", c_molt, "write a handoff snapshot when a chat gets long")
    sp = cmd("doctor", c_doctor, "health, disk/inode and secret checks")
    sp.add_argument("--fix", action="store_true")
    sp = cmd("backup", c_backup, "tar.gz + sha256 of the source of truth")
    sp.add_argument("--out", default=None)
    sp.add_argument("--verify", dest="verify_only", nargs="?", const="latest", default=None)
    sp.add_argument("--restore", default=None)
    sp.add_argument("--to", default=None)
    sp.add_argument("--force", action="store_true")
    sp = cmd("restore", c_restore, "restore a verified backup")
    sp.add_argument("file")
    sp.add_argument("--to", default=None)
    sp.add_argument("--force", action="store_true")
    cmd("reindex", c_reindex, "rebuild derived/ from data/")
    sp = cmd("stats", c_stats, "usage telemetry")
    sp.add_argument("--days", type=int, default=7)
    sp = cmd("standing", c_standing, "list, add or remove standing rules")
    sp.add_argument("action", nargs="?", choices=("list", "add", "rm"), default="list")
    sp.add_argument("text", nargs="*")
    sp.add_argument("--id", default=None)
    sp.add_argument("--handles", default=None, help="comma-separated @handles")
    sp.add_argument("--aliases", default=None)
    sp.add_argument("--keywords", default=None, help="action keywords, comma-separated")
    sp.add_argument("--agents", default=None, help="agents this rule is scoped to")
    sp.add_argument("--pin", action="store_true", help="always show this rule for its agents")
    sp = cmd("standing-check", c_standing_check, "probe that standing rules fire")
    sp.add_argument("--query", default=None)
    sp.add_argument("--handle", default=None)
    sp.add_argument("--expect", default=None, help="comma-separated rule ids that must fire")
    sp.add_argument("--probe", default=None, help="run one configured probe id")
    sp = cmd("hard", c_hard, "list, add or remove hard-rule summaries")
    sp.add_argument("action", nargs="?", choices=("list", "add", "rm"), default="list")
    sp.add_argument("text", nargs="*")
    sp.add_argument("--id", default=None)
    sp.add_argument("--actions", default=None, help="actions this rule gates, comma-separated")
    sp.add_argument("--allow-transport", default=None)
    sp.add_argument("--deny-transport", default=None)
    sp.add_argument("--require-attachment", action="store_true")
    sp.add_argument("--agents", default=None, help="agents allowed to take the action")
    sp = cmd("preflight", c_preflight, "gate an action on hard_rules.json")
    sp.add_argument("--action", required=True)
    sp.add_argument("--transport", default=None)
    sp.add_argument("--channel", default=None)
    sp.add_argument("--attachment", default=None)
    sp.add_argument("--file", default=None)
    sp.add_argument("--message", default="")
    sp.add_argument("--set", action="append", default=None, help="extra predicate field key=value")
    sp = cmd("fleet-check", c_fleet, "0-LLM standing probes and check-in adoption")
    sp.add_argument("--days", type=int, default=None)
    sp.add_argument("--target", type=float, default=None)
    return p


def main(argv=None):
    argv = sys.argv[1:] if argv is None else [str(a) for a in argv]
    if not argv:
        print(USAGE, file=sys.stderr)
        return 2
    if argv[0] in ("help", "-h", "--help") and len(argv) == 1:
        print(USAGE + "\n\ncommands: " + " ".join(COMMANDS))
        return 0
    parser = build_parser()
    try:
        ns = parser.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    if not getattr(ns, "func", None):
        print(USAGE, file=sys.stderr)
        return 2
    brain = Brain(getattr(ns, "dir", None), agent=getattr(ns, "agent", None) or os.environ.get("BRAIN_AGENT", "main"))
    try:
        return ns.func(brain, ns) or 0
    except BrainError as e:
        print("FAILED: %s" % e, file=sys.stderr)
        return e.code
    except BrokenPipeError:
        return 0
    finally:
        brain.close()


if __name__ == "__main__":
    raise SystemExit(main())
