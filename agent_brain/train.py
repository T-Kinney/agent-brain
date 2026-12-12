"""Deterministic trigger training: mine aliases and topics from the owner's own facts (no model calls)."""
import copy
import re
from collections import Counter, defaultdict

from . import store
from . import triggers as T
from .text import STOPWORDS, is_number, query_terms, words

RELATIONS = ("wife", "husband", "son", "daughter", "grandson", "granddaughter", "brother", "sister", "mom",
             "mother", "dad", "father", "friend", "neighbor", "neighbour", "doctor", "dentist", "pastor",
             "mechanic", "vet", "boss", "grandma", "grandpa", "aunt", "uncle", "cousin", "niece", "nephew",
             "partner", "cardiologist", "lawyer", "accountant", "landlord", "coach", "teacher", "agent")
_RELS = "|".join(RELATIONS)
NAME_REL = re.compile(r"\b([A-Z][a-z]+)\s*\((%s)\)" % _RELS)
REL_NAME = re.compile(r"\b((?i:%s))\s+([A-Z][a-z]+)\b" % _RELS)
NICK_CUE = re.compile(r"\b(?:goes by|called|nicknamed|aka)\s+([A-Z][a-z]+)")

NICKNAMES = {
    "robert": ["bob", "rob", "bobby", "robbie"], "william": ["bill", "will", "billy", "liam"],
    "elizabeth": ["liz", "beth", "betty", "lizzie", "eliza"], "margaret": ["maggie", "peggy", "meg"],
    "katherine": ["kate", "kathy", "katie"], "catherine": ["cathy", "kate", "cat"], "james": ["jim", "jimmy", "jamie"],
    "richard": ["rick", "rich", "dick", "ricky"], "michael": ["mike", "mikey"], "patricia": ["pat", "patty", "tricia"],
    "jennifer": ["jen", "jenny"], "thomas": ["tom", "tommy"], "charles": ["chuck", "charlie"],
    "joseph": ["joe", "joey"], "daniel": ["dan", "danny"], "matthew": ["matt"], "anthony": ["tony"],
    "christopher": ["chris"], "christine": ["chris", "chrissy"], "edward": ["ed", "eddie", "ted", "ned"],
    "theodore": ["ted", "teddy", "theo"], "jonathan": ["jon"], "nicholas": ["nick"], "alexander": ["alex"],
    "alexandra": ["alex", "lexi"], "benjamin": ["ben"], "samuel": ["sam"], "samantha": ["sam"],
    "stephen": ["steve"], "steven": ["steve"], "timothy": ["tim"], "gregory": ["greg"], "lawrence": ["larry"],
    "ronald": ["ron"], "donald": ["don"], "kenneth": ["ken", "kenny"], "raymond": ["ray"], "gerald": ["jerry"],
    "deborah": ["deb", "debbie"], "susan": ["sue", "susie"], "barbara": ["barb"], "rebecca": ["becky"],
    "victoria": ["vicky", "tori"], "jessica": ["jess"], "abigail": ["abby"], "dorothy": ["dot", "dottie"],
    "frances": ["fran"], "francis": ["frank"], "frederick": ["fred"], "harold": ["harry"], "henry": ["hank"],
    "john": ["jack", "johnny"], "andrew": ["andy", "drew"], "douglas": ["doug"], "zachary": ["zach"],
}
REVERSE = defaultdict(set)
for _full, _nicks in NICKNAMES.items():
    for _n in _nicks:
        REVERSE[_n].add(_full)


def _label(ent):
    return T.default_aliases(ent)[0] if T.default_aliases(ent) else ent


def mine(brain):
    """Return (proposed_map, stats). Never removes curated aliases."""
    tmap = T.load(brain.triggers_path)
    facts = [f for f in brain.active_facts() if f.get("type") != "draft"]
    by_ent = defaultdict(list)
    for f in facts:
        for e in f.get("entities") or []:
            by_ent[e].append(f)
    curated = {e: {T.norm_alias(a) for a in (s.get("aliases") or [])} for e, s in tmap["entities"].items()}
    known = {e: set(T.default_aliases(e)) | curated.get(e, set()) for e in by_ent}
    prop = defaultdict(set)
    generic = set()

    def names_of(ent):
        out = set()
        for a in known.get(ent, set()) | prop.get(ent, set()):
            out.update(a.split())
        return out

    # people & pets: nicknames first so relations can anchor on them
    for ent in by_ent:
        if ent.split(":")[0] not in ("person", "pet"):
            continue
        first = (T.default_aliases(ent) or [""])[0].split()[:1]
        for w in first:
            prop[ent].update(NICKNAMES.get(w, []))
            prop[ent].update(REVERSE.get(w, set()))
    for f in facts:
        people = [e for e in f.get("entities") or [] if e.split(":")[0] in ("person", "pet")]
        if len(people) != 1:
            continue
        ent = people[0]
        raw = f["summary"]
        for m in NICK_CUE.finditer(raw):
            prop[ent].add(m.group(1).lower())
        anchors = names_of(ent)
        rels = set()
        for m in NAME_REL.finditer(raw):
            if m.group(1).lower() in anchors:
                rels.add(m.group(2).lower())
        for m in REL_NAME.finditer(raw):
            if m.group(2).lower() in anchors:
                rels.add(m.group(1).lower())
        for rel in rels:
            prop[ent].update({"my %s" % rel, "our %s" % rel, rel})
            generic.add(rel)
    # things, places, projects: unique head nouns
    heads = defaultdict(set)
    for ent in by_ent:
        if ent.split(":")[0] in ("person", "pet"):
            continue
        alias = (T.default_aliases(ent) or [""])[0]
        if " " in alias:
            heads[alias.split()[-1]].add(ent)
    for head, ents in heads.items():
        if len(ents) == 1 and head not in STOPWORDS and len(head) > 2:
            ent = next(iter(ents))
            prop[ent].update({head, "my %s" % head})
            generic.add(head)
    # demote generic aliases that would fire on too many facts
    demoted = set()
    if len(facts) >= 20:
        wordsets = [set(words(f["summary"])) for f in facts]
        for a in sorted(generic):
            if sum(1 for ws in wordsets if a in ws) / len(facts) > 0.15:
                demoted.add(a)
    # topics: words that strongly co-occur with a tag
    inside, outside = defaultdict(Counter), Counter()
    for f in facts:
        content = set(w for w in query_terms(words(f["summary"])) if not is_number(w) and len(w) >= 4)
        for t in f.get("tags") or []:
            inside[t].update(content)
        outside.update(content)
    topics = copy.deepcopy(tmap.get("topics") or {})
    for t, cnt in inside.items():
        picks = [w for w, n in cnt.most_common() if n >= 2 and outside[w] - n <= 1 and w != t][:5]
        if picks:
            topics[t] = sorted(set(topics.get(t, [])) | set(picks) | {t})
    new = copy.deepcopy(tmap)
    added, new_ents = 0, 0
    alias_owner = defaultdict(set)
    for ent, als in prop.items():
        als = {a for a in als if a and a not in demoted and a not in known.get(ent, set())}
        if not als:
            continue
        if ent not in new["entities"]:
            new["entities"][ent] = {"label": _label(ent), "aliases": [], "boost": 1.0}
            new_ents += 1
        spec = new["entities"][ent]
        spec["aliases"] = sorted(set(spec.get("aliases") or []) | als)
        added += len(als)
    for ent, spec in new["entities"].items():
        for a in set(T.default_aliases(ent)) | {T.norm_alias(x) for x in spec.get("aliases") or []}:
            alias_owner[a].add(ent)
    for ent in by_ent:
        for a in T.default_aliases(ent):
            alias_owner[a].add(ent)
    ambiguous = sorted(a for a, ents in alias_owner.items() if len(ents) > 1)
    new["stopwords"] = sorted(set(new.get("stopwords") or []) | demoted)
    new["topics"] = topics
    stats = {"aliases_added": added, "new_entities": new_ents, "ambiguous": ambiguous,
             "demoted": sorted(demoted), "topics": len(topics), "entities": len(new["entities"])}
    store.atomic_write_json(brain.data / "triggers.proposed.json", new)
    return new, stats


def apply(brain, proposed):
    version = T.save(brain.triggers_path, proposed)
    brain.index().rebuild()
    return version


def misses_report(brain, days=30):
    rows, _ = store.read_rows(brain.events_path)
    cnt = Counter()
    for r in rows:
        if r.get("ev") == "cite":
            cnt.update(r.get("not_recalled") or [])
    return cnt.most_common(20)


def _phrase(msg, stop):
    ws = words(msg)
    runs, cur = [], []
    for w in ws:
        if w in stop or len(w) < 2:
            if cur:
                runs.append(cur)
            cur = []
        else:
            cur.append(w)
    if cur:
        runs.append(cur)
    if not runs:
        return None
    best = max(runs, key=lambda r: (len(r), runs.index(r)))
    return " ".join(best[:4])


def miss(brain, owner_words, expected, alias=None):
    """Learn from a missed recall: add the owner's phrasing as an alias and record an eval case."""
    from .core import BrainError
    brain.check_writable()
    f = brain.get(expected)
    if f.get("status") != "active":
        raise BrainError("%s is %s; point --expected at the active fact" % (expected, f.get("status")))
    tmap = T.load(brain.triggers_path)
    stop = STOPWORDS | {T.norm_alias(s) for s in tmap.get("stopwords") or []}
    phrase = T.norm_alias(alias) if alias else _phrase(owner_words, stop)
    if not phrase:
        raise BrainError("could not find a content phrase in the words; pass --alias")
    ents = f.get("entities") or []
    if ents:
        ent = ents[0]
        spec = tmap["entities"].setdefault(ent, {"label": _label(ent), "aliases": [], "boost": 1.0})
    else:
        ent = "fact:%s" % f["id"].split("-", 1)[1]
        spec = tmap["entities"].setdefault(ent, {"label": f["summary"][:40], "aliases": [], "boost": 1.0,
                                                  "facts": []})
        spec["facts"] = sorted(set(spec.get("facts") or []) | {f["id"]})
    spec["aliases"] = sorted(set(spec.get("aliases") or []) | {phrase})
    T.save(brain.triggers_path, tmap)
    brain.index().rebuild()
    cases = store.read_rows(brain.cases_path)[0]
    n_miss = sum(1 for c in cases if c.get("kind") == "miss")
    case = {"q": owner_words, "expect": [f["id"]], "kind": "miss", "split": "holdout" if n_miss % 2 else "train"}
    brain.eval_dir.mkdir(parents=True, exist_ok=True)
    store.locked_append(brain.cases_path, case)
    brain.log("miss", ids=[f["id"]])
    return phrase, ent, len(cases) + 1
