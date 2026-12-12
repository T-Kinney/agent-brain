"""Standing rules: handle normalisation, cap immunity, recall-first intake, probes."""
import json

from agent_brain import standing
from agent_brain.core import Brain
from agent_brain.text import tok


def test_norm_handle_collapses_at_sign_case_and_separators():
    assert standing.norm_handle("@Acme_Brand") == "acmebrand"
    assert standing.norm_handle("acme_brand") == "acmebrand"
    assert standing.norm_handle("ACME-BRAND") == "acmebrand"
    assert standing.norm_handle("@acme-brand") == "acmebrand"
    assert standing.norm_handle("@\u00c1cme_Brand") == "acmebrand"
    # A spaced name is an alias, not a handle key.
    assert standing.norm_handle("acme brand") == "acmebrand"
    assert "acmebrand" in standing.handles_in("please ping @Acme_Brand today")
    assert "acmebrand" in standing.handles_in("see acme_brand")
    assert "acmebrand" in standing.handles_in("ACME-BRAND launch")
    assert standing.handles_in("the acme brand channel") == set()


def test_handles_aliases_keywords_and_agent_pin(cli):
    code, out, err = cli(
        "standing", "add", "When speaking as @acme_brand, use the published voice guide.",
        "--id", "sr-acme-voice", "--handles", "@acme_brand", "--keywords", "publish,post")
    assert code == 0, err
    assert "STANDING sr-acme-voice" in out
    code, _, err = cli(
        "standing", "add", "The ops room alias is the internal name for the brand channel.",
        "--id", "sr-alias", "--aliases", "acme brand")
    assert code == 0, err
    code, _, err = cli(
        "standing", "add", "Ops-bot never restarts a unit without a work order id.",
        "--id", "sr-ops-pin", "--agents", "ops-bot", "--pin")
    assert code == 0, err
    code, _, err = cli(
        "standing", "add", "Publisher-bot is the only agent that may post.",
        "--id", "sr-pub-only", "--keywords", "publish", "--agents", "publisher-bot")
    assert code == 0, err

    path = cli.root / "data" / "standing_rules.json"
    queries = ("@Acme_Brand", "acme_brand", "ACME-BRAND", "@acme-brand", "please post as @acme_brand")
    for query in queries:
        hits = {h["id"] for h in standing.match_text(path, query, agent="main")}
        assert "sr-acme-voice" in hits, query
    # Spaced text is the alias, not the handle.
    spaced = {h["id"] for h in standing.match_text(path, "the acme brand channel", agent="main")}
    assert "sr-acme-voice" not in spaced and "sr-alias" in spaced

    ops = cli("turn", "hello there", "--tid", "pin1", "--agent", "ops-bot")
    assert ops[0] == 0, ops[2]
    assert "sr-ops-pin" in ops[1]
    assert "never restarts a unit without a work order id" in ops[1]
    other = cli("turn", "hello there", "--tid", "pin2", "--agent", "publisher-bot")
    assert "sr-ops-pin" not in other[1]
    scoped = cli("turn", "please publish the notes", "--tid", "pin3", "--agent", "ops-bot")
    assert "sr-pub-only" not in scoped[1]
    scoped_ok = cli("turn", "please publish the notes", "--tid", "pin4", "--agent", "publisher-bot")
    assert "sr-pub-only" in scoped_ok[1]


def test_standing_rules_ignore_token_cap_and_repeat_delta(cli, monkeypatch):
    cli("remember", "Launch checklist for the campaign lives in the ops folder.", "--tags", "launch")
    body = ("Use the published voice guide and do not invent claims. " * 40) + "END-OF-STANDING-RULE"
    assert tok(body) > 200
    code, _, err = cli("standing", "add", body, "--id", "sr-launch", "--keywords", "launch",
                       "--handles", "@acme_brand")
    assert code == 0, err
    code, out, err = cli("turn", "launch the campaign @Acme_Brand", "--tid", "c1", "--max-tokens", "30")
    assert code == 0, err
    assert "END-OF-STANDING-RULE" in out
    assert "unchanged since" not in out
    standing_lines = [line for line in out.splitlines() if line.startswith("[sr-launch]")]
    assert len(standing_lines) == 1
    assert "END-OF-STANDING-RULE" in standing_lines[0]
    assert "\u2026" not in standing_lines[0]
    assert tok(standing_lines[0]) > 30
    recall = [line for line in out.splitlines() if line.startswith("[nt-")]
    assert sum(tok(line) + 1 for line in recall) <= 30

    code, again, err = cli("turn", "launch the campaign @Acme_Brand", "--tid", "c2", "--max-tokens", "30")
    assert code == 0, err
    assert "unchanged since" in again
    assert "END-OF-STANDING-RULE" in again
    assert "[sr-launch]" in again

    monkeypatch.setenv("BRAIN_NO_DELTA", "1")
    _, third, _ = cli("turn", "launch the campaign @Acme_Brand", "--tid", "c3", "--max-tokens", "30")
    assert "unchanged since" not in third
    assert "END-OF-STANDING-RULE" in third

    monkeypatch.setenv("BRAIN_NO_STANDING", "1")
    _, hidden, _ = cli("turn", "launch the campaign @Acme_Brand", "--tid", "c4", "--max-tokens", "30")
    assert "END-OF-STANDING-RULE" not in hidden
    assert "STANDING:" not in hidden


def test_recall_first_intake_surfaces_standing_rule_before_the_new_note(cli):
    marker = "STANDING-DIGEST-RULE keep the editorial calendar"
    code, _, err = cli("standing", "add", marker, "--id", "sr-digest", "--keywords", "digest")
    assert code == 0, err
    # A note that shares the trigger is saved first, which is the shadowing case.
    code, first, err = cli("remember", "The digest draft is in the shared folder.", "--tags", "digest")
    assert code == 0, err
    assert first.index(marker) < first.index("REMEMBERED")
    code, out, err = cli("capture", "The digest draft moved to Monday.", "--tags", "digest", "--force")
    assert code == 0, err
    assert out.index("STANDING:") < out.index("REMEMBERED")
    assert "sr-digest" in out and marker in out
    new_id = out.strip().splitlines()[-1].split()[1]
    assert new_id.startswith("nt-")
    assert new_id != "sr-digest"

    b = Brain(cli.root)
    preview = b._preview_standing("digest update for the week")
    assert [h["id"] for h in preview] == ["sr-digest"]
    row = b.remember("Weekly digest update for the ops folder.", tags=["digest"], force=True)
    assert b.last_standing[0]["id"] == "sr-digest"
    assert row["id"] not in {h["id"] for h in b.last_standing}
    b.close()

    code, out, err = cli("remember", "The digest draft is in the shared folder.", "--tags", "digest")
    assert code == 2 and "DUPLICATE" in err
    assert marker in out and "REMEMBERED" not in out


def test_standing_check_probes_and_sample_queries(cli):
    cli("standing", "add", "Use the published voice guide.", "--id", "sr-acme-voice",
        "--handles", "@acme_brand")
    code, out, err = cli("standing-check", "--query", "ship it @Acme_Brand", "--expect", "sr-acme-voice")
    assert code == 0, err
    assert "PASS" in out and "sr-acme-voice" in out
    code, out, err = cli("standing-check", "--handle", "@acme_brand", "--expect", "sr-missing")
    assert code == 3
    assert "did not fire" in out and "sr-missing" in out
    code, _, err = cli("standing-check")
    assert code == 2 and "no sample query" in err

    doc = standing.load(cli.root / "data" / "standing_rules.json")
    doc["probes"] = [{"id": "p-acme", "query": "post as @acme_brand", "expect": ["sr-acme-voice"]}]
    standing.save(cli.root / "data" / "standing_rules.json", doc)
    code, out, err = cli("standing-check")
    assert code == 0, err
    assert "PASS probe p-acme" in out
    doc["probes"][0]["expect"] = ["sr-missing"]
    standing.save(cli.root / "data" / "standing_rules.json", doc)
    code, out, _ = cli("standing-check", "--probe", "p-acme")
    assert code == 3 and "FAIL" in out

    raw = json.loads((cli.root / "data" / "standing_rules.json").read_text())
    raw["rules"].append({"id": "sr-off", "text": "inactive rule", "keywords": ["voice"], "status": "inactive"})
    (cli.root / "data" / "standing_rules.json").write_text(json.dumps(raw))
    hits = standing.match_text(cli.root / "data" / "standing_rules.json", "voice guide", agent="main")
    assert "sr-off" not in {h["id"] for h in hits}


def test_corrupt_standing_registry_does_not_crash_turn(cli):
    (cli.root / "data" / "standing_rules.json").write_text("{not json\n")
    code, out, err = cli("turn", "hello @acme_brand", "--tid", "bad")
    assert code == 0, err
    assert "Traceback" not in err and "STANDING:" not in out
