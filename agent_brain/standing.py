"""Standing-rule registry: guaranteed recall outside the token cap.

Prose instructions drop out when ``@handles`` are not normalised, when the recall
packer truncates them, or when a repeat start replaces the block with an
"unchanged since" line. Rules in ``data/standing_rules.json`` are matched on
normalised handles, aliases and action keywords, and agent-pinned rules always
fire for their agent. Matches are printed in full, after the capped recall block.
"""
import json
import re
import unicodedata
from pathlib import Path

from . import store
from .flags import off
from .text import words

MAX_TEXT = 8000
_AT = re.compile(r"@([A-Za-z0-9][A-Za-z0-9_\-]*)")
_BARE = re.compile(r"(?<![A-Za-z0-9@])([A-Za-z0-9]*[_-][A-Za-z0-9_\-]*)")


def empty_registry():
    return {"version": 1, "updated": None, "rules": [], "probes": []}


def norm_handle(value):
    """Canonical handle key.

    ``@Acme_Brand``, ``acme_brand``, ``ACME-BRAND`` and ``@acme-brand`` all become
    ``acmebrand``. ``handles_in`` does not treat a spaced phrase as a handle; that
    phrase is an alias, matched on word boundaries.
    """
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower().strip()
    if text.startswith("@"):
        text = text[1:]
    return re.sub(r"[\s_\-.'\u2019]+", "", text)


def handles_in(text, explicit=None):
    """Handles mentioned in text, plus an explicit ``--handle`` value when given."""
    found = set()
    if explicit:
        key = norm_handle(explicit)
        if key:
            found.add(key)
    raw = unicodedata.normalize("NFKD", str(text or ""))
    raw = "".join(c for c in raw if not unicodedata.combining(c))
    for pattern in (_AT, _BARE):
        for match in pattern.finditer(raw):
            key = norm_handle(match.group(1))
            if key:
                found.add(key)
    return found


def _phrase(value):
    return " ".join(words(value))


def load(path):
    """Return a registry. A missing file is empty. A corrupt file is empty and sets ``_error``."""
    doc = empty_registry()
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return doc
    except OSError as exc:
        doc["_error"] = "unreadable: %s" % exc
        return doc
    try:
        data = json.loads(raw)
    except ValueError:
        doc["_error"] = "invalid JSON"
        return doc
    if not isinstance(data, dict):
        doc["_error"] = "expected a JSON object"
        return doc
    rules = data.get("rules") if isinstance(data.get("rules"), list) else []
    probes = data.get("probes") if isinstance(data.get("probes"), list) else []
    doc["version"] = int(data.get("version") or 1)
    doc["updated"] = data.get("updated")
    doc["rules"] = [r for r in rules if isinstance(r, dict)]
    doc["probes"] = [p for p in probes if isinstance(p, dict)]
    return doc


def save(path, doc):
    from .core import now_iso
    out = empty_registry()
    out["version"] = int(doc.get("version") or 1)
    out["updated"] = now_iso()
    out["rules"] = list(doc.get("rules") or [])
    out["probes"] = list(doc.get("probes") or [])
    store.atomic_write_json(path, out)
    return out


def _active(rule):
    return str(rule.get("status") or "active") == "active" and rule.get("id") and rule.get("text")


def _scoped(rule, agent):
    agents = [str(a) for a in (rule.get("agents") or []) if str(a).strip()]
    if not agents:
        return True
    return agent in agents


def match_text(path, query, agent="main", handle=None, honor_flag=True):
    """Rules that fire for this query. Corrupt registries yield no matches and do not raise.

    A pinned rule fires for every message from its agent (or from every agent, when
    it lists none). Other rules need a handle, alias or keyword hit, and a rule that
    lists agents only fires for those agents.

    ``honor_flag`` is set for turn and intake injection. Probes pass False so a
    ``BRAIN_NO_STANDING=1`` rollback hides rules from the model without blinding
    the compliance check.
    """
    if honor_flag and off("STANDING"):
        return []
    doc = load(path)
    if doc.get("_error"):
        return []
    found = handles_in(query, explicit=handle)
    padded = " %s " % " ".join(words(query))
    hits = []
    for rule in doc["rules"]:
        if not _active(rule):
            continue
        agents = [str(a) for a in (rule.get("agents") or []) if str(a).strip()]
        pinned = bool(rule.get("pinned")) and (not agents or agent in agents)
        if not pinned and not _scoped(rule, agent):
            continue
        reasons = []
        if pinned:
            reasons.append("pinned:%s" % (agent if agents else "*"))
        rule_handles = {norm_handle(h) for h in (rule.get("handles") or [])}
        rule_handles.discard("")
        if rule_handles & found:
            reasons.append("handle")
        for alias in rule.get("aliases") or []:
            phrase = _phrase(alias)
            if phrase and (" %s " % phrase) in padded:
                reasons.append("alias")
                break
        for keyword in rule.get("keywords") or []:
            phrase = _phrase(keyword)
            if phrase and (" %s " % phrase) in padded:
                reasons.append("keyword")
                break
        # A scoped rule that is not pinned still needs a trigger. A pin is itself a trigger.
        if not reasons:
            continue
        hits.append({
            "id": str(rule["id"]),
            "text": str(rule.get("text") or "").rstrip(),
            "reasons": reasons,
        })
    return hits


def render_block(hits):
    """Full rule text. Nothing here is trimmed to the recall budget."""
    if not hits:
        return ""
    lines = ["STANDING:"]
    for hit in hits:
        lines.append("[%s] %s" % (hit["id"], hit["text"]))
    return "\n".join(lines)


def run_probes(path, probes, agent="main"):
    """Run probe dicts. Each probe needs ``expect`` (rule ids that must fire)."""
    doc = load(path)
    if doc.get("_error"):
        return [{"id": "registry", "ok": False, "missing": [], "got": [],
                 "detail": "standing_rules.json: %s" % doc["_error"]}]
    results = []
    for probe in probes:
        pid = str(probe.get("id") or probe.get("query") or probe.get("handle") or "probe")
        expect = [str(x) for x in (probe.get("expect") or []) if str(x).strip()]
        if not expect:
            results.append({"id": pid, "ok": False, "missing": [], "got": [],
                            "detail": "probe has no expect ids"})
            continue
        hits = match_text(path, probe.get("query") or "", agent=probe.get("agent") or agent,
                          handle=probe.get("handle"), honor_flag=False)
        got = [h["id"] for h in hits]
        missing = [e for e in expect if e not in got]
        results.append({"id": pid, "ok": not missing, "missing": missing, "got": got,
                        "detail": "" if not missing else "expected %s did not fire (got: %s)"
                        % (", ".join(missing), ", ".join(got) or "none")})
    return results


def add_rule(path, text, rule_id=None, handles=(), aliases=(), keywords=(), agents=(), pinned=False):
    from .core import BrainError, sha1
    from .guards import secret_reason
    text = " ".join(str(text or "").split())
    if not text:
        raise BrainError("standing rule text is empty")
    if len(text) > MAX_TEXT:
        raise BrainError("standing rule is longer than %d characters" % MAX_TEXT)
    if secret_reason(text):
        raise BrainError("looks like a secret; not stored")
    agents = [str(a).strip() for a in agents if str(a).strip()]
    doc = load(path)
    if doc.get("_error"):
        raise BrainError("standing_rules.json: %s" % doc["_error"])
    taken = {r.get("id") for r in doc["rules"]}
    if rule_id:
        rule_id = str(rule_id).strip()
        if not re.match(r"^[a-z][a-z0-9-]{0,40}$", rule_id):
            raise BrainError("rule id must look like sr-acme-voice (lowercase, digits, hyphens)")
        if rule_id in taken:
            raise BrainError("standing rule %s already exists" % rule_id)
    else:
        n = 0
        while True:
            rule_id = "sr-%s" % sha1(text + ("#%d" % n if n else ""))[:6]
            if rule_id not in taken:
                break
            n += 1
    rule = {"id": rule_id, "text": text, "handles": [h for h in handles if str(h).strip()],
            "aliases": [a for a in aliases if str(a).strip()],
            "keywords": [k for k in keywords if str(k).strip()],
            "agents": agents, "pinned": bool(pinned), "status": "active"}
    doc["rules"].append(rule)
    doc["version"] = int(doc.get("version") or 1) + 1
    save(path, doc)
    return rule


def remove_rule(path, rule_id):
    from .core import BrainError
    doc = load(path)
    if doc.get("_error"):
        raise BrainError("standing_rules.json: %s" % doc["_error"])
    kept = [r for r in doc["rules"] if r.get("id") != rule_id]
    if len(kept) == len(doc["rules"]):
        raise BrainError("no standing rule %s" % rule_id)
    doc["rules"] = kept
    doc["version"] = int(doc.get("version") or 1) + 1
    save(path, doc)
