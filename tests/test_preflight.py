"""Hard-rule preflight: pass and fail exit codes, attachments, predicates, pin."""
import json

from agent_brain.text import tok


def _write_rules(cli):
    doc = {
        "version": 1,
        "rules": [
            {
                "id": "hr-publish-channel",
                "summary": "Publish only on the approved channel with the brief attached.",
                "actions": ["publish", "post"],
                "allow_transport": ["approved-channel"],
                "require_attachment": True,
                "allow_agents": ["publisher-bot", "ops-bot"],
                "predicates": [
                    {"op": "nonempty", "field": "message"},
                    {"op": "regex", "field": "message", "pattern": "brief"},
                    {"op": "equals", "field": "ticket", "values": ["WO-100"]},
                ],
            },
            {
                "id": "hr-no-dm",
                "summary": "Never send a direct message.",
                "actions": ["publish", "send"],
                "deny_transport": ["dm"],
            },
        ],
    }
    (cli.root / "data" / "hard_rules.json").write_text(json.dumps(doc))


def test_preflight_pass_and_fail_exit_codes(cli, tmp_path, monkeypatch):
    _write_rules(cli)
    brief = tmp_path / "brief.md"
    brief.write_text("SUPER-SECRET-MARKER brief for the launch\n")
    code, out, err = cli(
        "preflight", "--action", "publish", "--transport", "approved-channel",
        "--attachment", str(brief), "--message", "brief attached", "--set", "ticket=WO-100",
        "--agent", "publisher-bot")
    assert code == 0, err
    assert "PREFLIGHT OK action=publish checked=2" in out
    assert "SUPER-SECRET-MARKER" not in out and "SUPER-SECRET-MARKER" not in err

    code, out, err = cli(
        "preflight", "--action", "publish", "--channel", "Approved-Channel",
        "--file", str(brief), "--message", "see the brief", "--set", "ticket=WO-100",
        "--agent", "ops-bot")
    assert code == 0, err

    empty = tmp_path / "empty.txt"
    empty.write_text("")
    code, out, err = cli(
        "preflight", "--action", "publish", "--transport", "dm", "--attachment", str(empty),
        "--message", "", "--agent", "stranger-bot")
    assert code == 2
    assert "FAILED: hr-publish-channel:" in err
    assert "FAILED: hr-no-dm:" in err
    assert "not allowed" in err and "empty" in err and "denied" in err
    assert "SUPER-SECRET-MARKER" not in err
    assert "PREFLIGHT OK" not in out

    code, out, err = cli("preflight", "--action", "draft", "--agent", "publisher-bot")
    assert code == 0, err
    assert "checked=0" in out

    monkeypatch.setenv("BRAIN_NO_PREFLIGHT", "1")
    code, out, err = cli("preflight", "--action", "publish", "--transport", "dm")
    assert code == 0, err
    assert "PREFLIGHT skipped" in out
    assert "FAILED:" not in err


def test_unknown_predicate_fails_closed(cli):
    (cli.root / "data" / "hard_rules.json").write_text(json.dumps({
        "version": 1,
        "rules": [{
            "id": "hr-custom",
            "summary": "Custom gate.",
            "actions": ["publish"],
            "predicates": [{"op": "eval", "field": "message"}],
        }],
    }))
    code, _, err = cli("preflight", "--action", "publish", "--message", "hello")
    assert code == 2
    assert "FAILED: hr-custom:" in err and "unknown predicate" in err


def test_hard_rule_summaries_are_pinned_on_turn(cli, monkeypatch):
    summary = " ".join(["alpha"] * 12 + ["UNIQUE-TAIL-WORD"])
    code, _, err = cli("hard", "add", summary, "--id", "hr-long", "--actions", "publish",
                       "--allow-transport", "approved-channel")
    assert code == 0, err
    code, out, err = cli("turn", "hello there", "--tid", "h1")
    assert code == 0, err
    hard = [line for line in out.splitlines() if line.startswith("HARD:")]
    assert len(hard) == 1
    assert "hr-long" in hard[0]
    assert "UNIQUE-TAIL-WORD" not in hard[0]
    assert tok(hard[0]) <= 60

    monkeypatch.setenv("BRAIN_NO_HARD", "1")
    _, hidden, _ = cli("turn", "hello there", "--tid", "h2")
    assert not any(line.startswith("HARD:") for line in hidden.splitlines())
