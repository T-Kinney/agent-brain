"""Zero-LLM fleet compliance: standing-rule probes and session check-in adoption.

The check never calls a model. A truncated or undecodable JSONL line is skipped
and counted. It does not abort the run. ``BRAIN_NO_FLEET=1`` skips the check.
"""
import os
from datetime import datetime, timedelta

from . import standing
from . import store
from .core import parse_ts
from .flags import off

DEFAULT_TARGET = 0.70
CHECKIN_EVENTS = frozenset({"turn", "checkin"})


def empty_fleet():
    return {"adoption_target": DEFAULT_TARGET, "window_days": 7, "agents": []}


def load(path):
    doc = empty_fleet()
    try:
        raw = open(str(path), encoding="utf-8").read()
    except FileNotFoundError:
        return doc
    except OSError as exc:
        doc["_error"] = "unreadable: %s" % exc
        return doc
    try:
        import json
        data = json.loads(raw)
    except ValueError:
        doc["_error"] = "invalid JSON"
        return doc
    if not isinstance(data, dict):
        doc["_error"] = "expected a JSON object"
        return doc
    try:
        target = float(data.get("adoption_target", DEFAULT_TARGET))
    except (TypeError, ValueError):
        doc["_error"] = "adoption_target must be a number between 0 and 1"
        return doc
    if not 0.0 <= target <= 1.0:
        doc["_error"] = "adoption_target must be between 0 and 1"
        return doc
    try:
        days = int(data.get("window_days", 7))
    except (TypeError, ValueError):
        doc["_error"] = "window_days must be an integer"
        return doc
    agents = []
    for item in data.get("agents") or []:
        if isinstance(item, str) and item.strip():
            agents.append(item.strip())
        elif isinstance(item, dict) and str(item.get("id") or "").strip():
            agents.append(str(item["id"]).strip())
    doc["adoption_target"] = target
    doc["window_days"] = days
    doc["agents"] = agents
    return doc


def save(path, doc):
    from . import store as store_mod
    out = empty_fleet()
    out["adoption_target"] = float(doc.get("adoption_target", DEFAULT_TARGET))
    out["window_days"] = int(doc.get("window_days", 7))
    out["agents"] = list(doc.get("agents") or [])
    store_mod.atomic_write_json(path, out)
    return out


def read_log(path):
    """Return ``(rows, skipped)``. Malformed, truncated and undecodable lines are skipped."""
    try:
        return store.read_rows(path)
    except OSError:
        return [], 1


def adoption(events, agents, days):
    """Fraction of configured agents with a turn or check-in inside the window.

    ``rate`` is ``None`` when no agents are configured (nothing to score).
    """
    cutoff = datetime.now().astimezone() - timedelta(days=days)
    configured = list(dict.fromkeys(agents))
    seen = set()
    for event in events:
        if event.get("ev") not in CHECKIN_EVENTS:
            continue
        ts = parse_ts(event.get("ts"))
        if ts is None or ts < cutoff:
            continue
        agent = event.get("agent")
        if agent in configured:
            seen.add(agent)
    if not configured:
        return None, [], []
    missing = [a for a in configured if a not in seen]
    rate = len(seen) / len(configured)
    return rate, sorted(seen), missing


def _target(override, doc):
    if override is not None:
        return float(override)
    env = os.environ.get("BRAIN_FLEET_TARGET")
    if env:
        return float(env)
    return float(doc.get("adoption_target", DEFAULT_TARGET))


def check(brain, days=None, target=None):
    """Run probes and adoption. Never raises on a bad log line.

    ``ok`` is False when probes miss, adoption is under the target, or config is
    unreadable. Skipped log lines alone do not fail the check.
    """
    if off("FLEET"):
        return {"ok": True, "skipped": True, "probes": [], "adoption": None,
                "target": None, "missing": [], "checked_in": [], "skipped_lines": 0,
                "detail": "skipped (BRAIN_NO_FLEET=1)"}
    fleet = load(brain.fleet_path)
    standing_doc = standing.load(brain.standing_path)
    problems = []
    if fleet.get("_error"):
        problems.append("fleet.json: %s" % fleet["_error"])
    if standing_doc.get("_error"):
        problems.append("standing_rules.json: %s" % standing_doc["_error"])
    window = int(days if days is not None else fleet.get("window_days") or 7)
    try:
        goal = _target(target, fleet)
    except (TypeError, ValueError):
        goal = None
        problems.append("adoption target is not a number")
    else:
        if goal is None or not 0.0 <= float(goal) <= 1.0:
            problems.append("adoption target must be between 0 and 1")
            goal = None
    events, skipped = read_log(brain.events_path)
    rate, checked_in, missing = adoption(events, fleet.get("agents") or [], window)
    probes = standing.run_probes(brain.standing_path, standing_doc.get("probes") or [], agent=brain.agent)
    probe_fail = [p for p in probes if not p.get("ok")]
    adoption_ok = True
    if rate is not None and goal is not None and rate + 1e-12 < float(goal):
        adoption_ok = False
    ok = not problems and not probe_fail and adoption_ok
    return {
        "ok": ok,
        "skipped": False,
        "probes": probes,
        "probe_failures": len(probe_fail),
        "adoption": rate,
        "target": goal,
        "window_days": window,
        "missing": missing,
        "checked_in": checked_in,
        "agents": list(fleet.get("agents") or []),
        "skipped_lines": skipped,
        "problems": problems,
        "detail": "",
    }


def format_report(result):
    if result.get("skipped"):
        return "FLEET skipped (BRAIN_NO_FLEET=1)"
    lines = []
    for problem in result.get("problems") or []:
        lines.append("FAIL %s" % problem)
    probes = result.get("probes") or []
    if not probes and not any(str(p).startswith("standing_rules") for p in result.get("problems") or []):
        lines.append("STANDING PROBES none configured")
    else:
        bad = [p for p in probes if not p.get("ok")]
        lines.append("STANDING PROBES %d/%d fire" % (len(probes) - len(bad), len(probes)))
        for probe in bad:
            lines.append("FAIL probe %s: %s" % (probe.get("id"), probe.get("detail") or "did not fire"))
    rate = result.get("adoption")
    goal = result.get("target")
    if rate is None:
        lines.append("ADOPTION n/a (no agents configured)")
    elif goal is None:
        lines.append("ADOPTION target unreadable")
    else:
        # Score adoption on its own so a probe failure does not hide a passing check-in rate.
        status = "FAIL" if goal is not None and rate + 1e-12 < float(goal) else "PASS"
        extra = ""
        if result.get("missing"):
            extra = " missing: %s" % ", ".join(result["missing"])
        lines.append("ADOPTION %d/%d (%.0f%%) target %.0f%% %s%s" % (
            len(result.get("checked_in") or []), len(result.get("agents") or []),
            100 * rate, 100 * float(goal or 0), status, extra))
    skipped = int(result.get("skipped_lines") or 0)
    if skipped:
        lines.append("LOG skipped %d malformed line%s" % (skipped, "" if skipped == 1 else "s"))
    else:
        lines.append("LOG ok")
    lines.append("FLEET %s" % ("PASS" if result.get("ok") else "FAIL"))
    return "\n".join(lines)
