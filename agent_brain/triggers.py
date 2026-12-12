"""Tier 2 trigger map: entities, aliases, topics, stopwords and ranking weights (data/triggers.json)."""
import json
import os
from pathlib import Path

from . import store
from .text import words

DEFAULT_WEIGHTS = {
    "alias": 3.0,
    "bm25": 1.0,
    "coverage": 1.0,
    "tag": 0.3,
    "recency": 0.2,
    "priority": 0.3,
    "retention": 0.15,
    "owner_lane_tokens": 80,
    "floor_ratio": 0.6,
}
KEEP_VERSIONS = 5


def empty_map():
    return {"version": 0, "updated": None, "entities": {}, "topics": {}, "stopwords": [],
            "weights": dict(DEFAULT_WEIGHTS)}


def load(path):
    try:
        with open(str(path), encoding="utf-8") as fh:
            data = json.load(fh)
    except (FileNotFoundError, ValueError):
        data = {}
    base = empty_map()
    base.update({k: v for k, v in data.items() if k in base})
    weights = dict(DEFAULT_WEIGHTS)
    weights.update(base.get("weights") or {})
    base["weights"] = weights
    return base


def save(path, tmap):
    """Atomically write a new version, keeping the previous KEEP_VERSIONS versions as triggers.json.v<N>."""
    from .core import now_iso
    path = Path(path)
    old = load(path)
    if path.exists():
        store.atomic_write(str(path) + ".v%d" % old.get("version", 0), path.read_text(encoding="utf-8"))
        versions = sorted(path.parent.glob(path.name + ".v*"),
                          key=lambda p: int(p.name.rsplit(".v", 1)[1]) if p.name.rsplit(".v", 1)[1].isdigit() else -1)
        for stale in versions[:-KEEP_VERSIONS]:
            os.remove(stale)
    tmap = dict(tmap)
    tmap["version"] = int(old.get("version", 0)) + 1
    tmap["updated"] = now_iso()
    store.atomic_write_json(path, tmap)
    return tmap["version"]


def norm_alias(alias):
    return " ".join(words(alias))


def default_aliases(entity):
    _, _, slug = entity.partition(":")
    alias = norm_alias(slug.replace("-", " ").replace("_", " "))
    return [alias] if alias else []


def alias_rows(tmap, entities):
    """{(alias, entity): boost} from entity defaults plus the curated map, minus stopwords."""
    stop = {norm_alias(s) for s in tmap.get("stopwords") or []}
    rows = {}
    for ent in entities:
        for a in default_aliases(ent):
            rows[(a, ent)] = 1.0
    for ent, spec in (tmap.get("entities") or {}).items():
        boost = float(spec.get("boost", 1.0))
        for a in default_aliases(ent) + [norm_alias(x) for x in spec.get("aliases") or []]:
            if a:
                rows[(a, ent)] = boost
    return {k: v for k, v in rows.items() if k[0] not in stop}


def explicit_facts(tmap):
    for ent, spec in (tmap.get("entities") or {}).items():
        for fid in spec.get("facts") or []:
            yield ent, fid
