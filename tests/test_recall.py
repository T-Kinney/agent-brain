import json
import re

from agent_brain import evalset, store
from agent_brain.core import Brain
from agent_brain.text import tok

from conftest import HAND_CASES, NEGATIVES


def _recall_ids(cli, q, budget=250):
    b = Brain(cli.root)
    try:
        return b.recaller().recall_ids(q, budget)[0]
    finally:
        b.close()


def test_turn_output_contract(loaded):
    cli, ids = loaded
    code, out, _ = cli("turn", "When is Maria's birthday?", "--tid", "t1")
    assert code == 0
    lines = out.strip().splitlines()
    assert re.match(r"TURN ir-[0-9a-f]{6} tid=t1 clauses=1 logged", lines[0])
    assert lines[1].startswith("GUARDS: ")
    assert any(l.startswith("DUE: ") and ids["call_patel"] in l and "OVERDUE 3d" in l for l in lines)
    assert "RECALL:" in lines
    first = lines[lines.index("RECALL:") + 1]
    assert first.startswith("[%s]" % ids["maria_bday"])
    assert lines[-1].startswith("(") and "brain expand" in lines[-1]


def test_three_tier_recall_hand_cases_at_least_95_percent(loaded):
    cli, ids = loaded
    misses, n = [], 0
    for q, keys, _split in HAND_CASES:
        got = _recall_ids(cli, q)[:5]
        n += 1
        if not all(ids[k] in got for k in keys):
            misses.append((q, keys, got))
    rate = 1 - len(misses) / n
    assert rate >= 0.95, "Recall@5 %.1f%%; misses: %s" % (100 * rate, misses)


def test_negative_prompts_do_not_leak(loaded):
    cli, _ = loaded
    for q in NEGATIVES:
        assert _recall_ids(cli, q) == [], q
        _, out, _ = cli("turn", q, "--tid", "neg")
        assert "RECALL: no matching facts" in out


def test_trained_aliases_nicknames_and_relationships(loaded):
    cli, ids = loaded
    tmap = json.loads((cli.root / "data" / "triggers.json").read_text())
    maria = set(tmap["entities"]["person:maria"]["aliases"])
    assert {"my daughter", "daughter"} <= maria
    assert "bob" in tmap["entities"]["person:robert"]["aliases"]
    assert "liz" in tmap["entities"]["person:elizabeth"]["aliases"]
    assert "my grandson" in tmap["entities"]["person:leo"]["aliases"]
    assert "cabin" in tmap["entities"]["place:lake-cabin"]["aliases"]
    assert ids["maria_bday"] in _recall_ids(cli, "remind me what my daughter likes")[:5]
    assert ids["bob_plants"] in _recall_ids(cli, "is Bobby around this weekend?")[:5]
    assert ids["leo_bday"] in _recall_ids(cli, "the grandson's favorite toys")[:5]
    assert tmap["topics"], "topic words should be mined from tags"


def test_hard_token_cap_on_huge_brain_and_message(cli):
    b = Brain(cli.root)
    rows = []
    for i in range(2000):
        rows.append({"id": "nt-%06x" % i, "v": 1, "type": "note", "priority": 2, "created": "2026-01-01T00:00:00+00:00",
                     "updated": "2026-01-01T00:00:00+00:00", "tags": ["garden"], "entities": ["project:garden"],
                     "summary": ("Garden note %d about tomatoes peppers beans compost watering schedule and the fence "
                                 "by the shed near the maple tree %s" % (i, "x" * (i % 60)))[:200],
                     "status": "active", "pinned": False})
    store.rewrite_rows(b.facts_path, rows)
    b.index().rebuild()
    b.close()
    msg = " ".join(["garden tomatoes compost fence watering peppers beans shed maple"] * 220)
    for mt in (250, 120, 40):
        code, out, _ = cli("turn", msg, "--tid", "cap", "--max-tokens", mt)
        assert code == 0
        body = [l for l in out.splitlines() if not l.startswith(("REJECTED BEFORE", "HINT"))]
        recall = [l for l in body if l.startswith("[nt-")]
        assert sum(tok(l) + 1 for l in recall) <= mt
        assert tok("\n".join(body)) <= mt + 50
    code, out, _ = cli("recall", msg, "--max-tokens", 250, "--json")
    assert json.loads(out)["tokens"] <= 250


def test_multi_clause_message_finds_both(loaded):
    cli, ids = loaded
    got = _recall_ids(cli, "Book the oil change for the truck, and what does Leo want for his birthday?")[:5]
    assert ids["oil"] in got and ids["leo_bday"] in got


def test_past_reference_hint(loaded):
    cli, _ = loaded
    _, out, _ = cli("turn", "remember when we talked about the zeppelin museum?", "--tid", "h1")
    assert "HINT: no fact found" in out


def test_q_recall_and_filters(loaded):
    cli, ids = loaded
    _, out, _ = cli("q", "birthday", "-k", "3")
    assert len(out.strip().splitlines()) == 3
    _, out, _ = cli("q", "--type", "commitment")
    assert ids["ava_card"] in out and ids["oil"] not in out
    _, out, _ = cli("q", "--entity", "person:leo")
    assert ids["leo_bday"] in out and ids["leo_soccer"] in out
    _, out, _ = cli("recall", "furnace filter size")
    assert out.startswith("[%s]" % ids["furnace"])


def test_test_recall_command_passes_and_reports(loaded):
    cli, ids = loaded
    hand = [{"q": q, "expect": [ids[k] for k in keys], "kind": "hand", "split": s} for q, keys, s in HAND_CASES]
    hand += [{"q": q, "expect": [], "kind": "negative", "split": "holdout"} for q in NEGATIVES]
    store.rewrite_rows(cli.root / "eval" / "recall_cases.jsonl", hand)
    code, out, err = cli("test-recall", "--json")
    rep = json.loads(out)
    assert code == 0, (rep["misses"], err)
    assert rep["pass"] and rep["recall5_holdout"] >= 0.95 and rep["negative_leaks"] == 0
    assert rep["tokens_p95"] <= 250 and rep["over_cap"] == 0
    assert rep["holdout"] / (rep["train"] + rep["holdout"]) >= 0.3
    code, out, _ = cli("test-recall")
    assert "RESULT PASS" in out and "Recall@5" in out
    assert len(list((cli.root / "eval" / "results").glob("*.json"))) == 2


def test_test_recall_tune_uses_train_only(loaded):
    cli, _ = loaded
    code, out, _ = cli("test-recall", "--tune")
    assert "TUNED weights" in out and code == 0


def test_miss_learns_alias_and_case(loaded):
    cli, ids = loaded
    q = "what's going on with the old beater"
    assert ids["oil"] not in _recall_ids(cli, q)[:5]
    code, out, err = cli("miss", q, "--expected", ids["oil"])
    assert code == 0, err
    assert out.startswith('LEARNED alias "old beater" -> thing:blue-pickup')
    assert ids["oil"] in _recall_ids(cli, q)[:5]
    cases = store.read_rows(cli.root / "eval" / "recall_cases.jsonl")[0]
    assert any(c["kind"] == "miss" and c["q"] == q for c in cases)


def test_generated_eval_set_has_holdout(loaded):
    cli, _ = loaded
    b = Brain(cli.root)
    cases = evalset.generate(b)
    b.close()
    pos = [c for c in cases if c["expect"]]
    assert len(pos) >= 30
    assert sum(c["split"] == "holdout" for c in cases) / len(cases) >= 0.3
    assert sum(1 for c in cases if not c["expect"]) >= 1
