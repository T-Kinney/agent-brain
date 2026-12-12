"""Zero-LLM fleet check: probes, adoption threshold, corrupt JSONL tolerance."""
import json
from datetime import datetime, timedelta

from agent_brain import standing, store
from agent_brain.core import Brain


def _ts(days_ago=0):
    return (datetime.now().astimezone() - timedelta(days=days_ago)).isoformat(timespec="seconds")


def _event(agent, days_ago=0, ev="turn"):
    return {"ts": _ts(days_ago), "ev": ev, "agent": agent, "tid": "s-%s" % agent, "recall_ids": []}


def _configure(cli, agents, probes=None, target=0.70):
    (cli.root / "data" / "fleet.json").write_text(json.dumps({
        "adoption_target": target, "window_days": 7, "agents": agents}))
    if probes is not None:
        doc = standing.load(cli.root / "data" / "standing_rules.json")
        doc["probes"] = probes
        standing.save(cli.root / "data" / "standing_rules.json", doc)


def test_fresh_fleet_check_passes_when_nothing_is_configured(cli):
    code, out, err = cli("fleet-check")
    assert code == 0, err
    assert "STANDING PROBES none configured" in out
    assert "ADOPTION n/a" in out
    assert "FLEET PASS" in out
    assert "Traceback" not in err


def test_fleet_check_skips_truncated_and_undecodable_lines(cli):
    cli("standing", "add", "Use the published voice guide.", "--id", "sr-acme-voice",
        "--handles", "@acme_brand")
    _configure(cli, ["publisher-bot", "ops-bot"], probes=[
        {"id": "p-acme", "query": "post as @acme_brand", "expect": ["sr-acme-voice"]}])
    path = cli.root / "data" / "events.jsonl"
    blob = (json.dumps(_event("publisher-bot")) + "\n").encode()
    blob += b'{"ev":"turn","agent":"publisher-bot","ts":"2026-12-12T00:00:00+00:00"\n'
    blob += b'\xff{"ev":"turn"}\n'
    blob += (json.dumps(_event("ops-bot", ev="checkin")) + "\n").encode()
    path.write_bytes(blob)
    rows, bad = store.read_rows(path)
    assert bad == 2
    assert {r["agent"] for r in rows} == {"publisher-bot", "ops-bot"}

    code, out, err = cli("fleet-check")
    assert code == 0, err
    assert "Traceback" not in err + out
    assert "STANDING PROBES 1/1 fire" in out
    assert "ADOPTION 2/2 (100%) target 70% PASS" in out
    assert "LOG skipped 2 malformed lines" in out
    assert "FLEET PASS" in out

    code, doctor, derr = cli("doctor")
    assert "Traceback" not in derr
    assert code == 3
    assert "unparseable" in doctor or "torn" in doctor


def test_adoption_threshold_and_probe_failure(cli, monkeypatch):
    _configure(cli, ["publisher-bot", "ops-bot"])
    path = cli.root / "data" / "events.jsonl"
    store.locked_append(path, _event("publisher-bot"))
    store.locked_append(path, _event("publisher-bot", days_ago=30))
    code, out, err = cli("fleet-check")
    assert code == 3, out
    assert "Traceback" not in err
    assert "ADOPTION 1/2 (50%) target 70% FAIL missing: ops-bot" in out
    assert "FLEET FAIL" in out

    code, out, err = cli("fleet-check", "--target", "0.5")
    assert code == 0, err
    assert "target 50% PASS" in out

    cli("standing", "add", "Use the published voice guide.", "--id", "sr-acme-voice",
        "--handles", "@acme_brand")
    store.locked_append(path, _event("ops-bot"))
    _configure(cli, ["publisher-bot", "ops-bot"], probes=[
        {"id": "p-miss", "query": "post as @acme_brand", "expect": ["sr-missing"]}])
    code, out, err = cli("fleet-check")
    assert code == 3
    assert "did not fire" in out and "sr-missing" in out
    assert "ADOPTION 2/2 (100%) target 70% PASS" in out
    assert "FLEET FAIL" in out

    monkeypatch.setenv("BRAIN_NO_FLEET", "1")
    code, out, err = cli("fleet-check")
    assert code == 0, err
    assert "FLEET skipped" in out


def test_corrupt_fleet_config_is_a_failure_not_a_crash(cli):
    (cli.root / "data" / "fleet.json").write_text("{truncated after a disk-full write")
    code, out, err = cli("fleet-check")
    assert code == 3
    assert "Traceback" not in err + out
    assert "invalid JSON" in out
    assert "FLEET FAIL" in out


def test_brain_preview_reads_rules_before_append(cli):
    cli("standing", "add", "STANDING-BEFORE-WRITE", "--id", "sr-before", "--keywords", "checklist")
    b = Brain(cli.root)
    try:
        assert b.last_standing == []
        row = b.remember("Checklist for the weekly ops review.", tags=["checklist"])
        assert b.last_standing and b.last_standing[0]["text"] == "STANDING-BEFORE-WRITE"
        saved = b.facts()[row["id"]]
        assert "STANDING-BEFORE-WRITE" not in saved["summary"]
        assert "standing" not in saved
    finally:
        b.close()
