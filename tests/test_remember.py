import os

import pytest

from agent_brain.core import Brain, BrainError
from agent_brain.guards import secret_reason


def test_init_is_idempotent_and_refuses_unsafe_dirs(tmp_path, cli):
    code, out, _ = cli("init")
    assert code == 0 and "INIT OK" in out
    from conftest import CLI
    for bad in ("build", "dist", ".cache", "target"):
        code, _, err = CLI(tmp_path / bad / "brain")("init")
        assert code == 2 and "refusing" in err
    code, _, _ = CLI(tmp_path / "build" / "brain")("init", "--allow-unsafe")
    assert code == 0


def test_remember_prints_id_only_after_read_back(cli):
    code, out, err = cli("remember", "Prefers window seats on flights.", "--type", "preference", "--tags", "travel")
    assert code == 0, err
    assert out.startswith("REMEMBERED nt-")
    fid = out.split()[1]
    b = Brain(cli.root)
    assert b.facts()[fid]["summary"] == "Prefers window seats on flights."
    assert b.index().has(fid)


def test_remember_verb_aliases(cli):
    facts = {"note": "Dentist is Dr. Lowe on Elm Street.", "save": "Prefers aisle seats on trains.",
             "add": "Recycling goes out every other Tuesday.", "record": "Library card renews in January.",
             "write": "Favorite hymn is Amazing Grace."}
    for verb, text in facts.items():
        code, out, err = cli(verb, text, "--tags", "verb-%s" % verb)
        assert code == 0, err
        assert "REMEMBERED" in out


def test_failed_read_back_never_says_remembered(cli, monkeypatch):
    b = Brain(cli.root)
    real = b.facts
    monkeypatch.setattr(b, "facts", lambda: {k: v for k, v in real().items() if "lost write" not in v["summary"]})
    with pytest.raises(BrainError, match="NOT saved"):
        b.remember("This is a lost write test.", tags=["writes"])


def _fake(*parts):
    return "".join(parts)


@pytest.mark.parametrize("text", [
    "Card is 4111 1111 1111 1111 for groceries",
    "SSN 123-45-6789 on the form",
    "bank password: hunter2",
    "The PIN is 4455",
    "key " + _fake("gh", "p_", "a" * 36),
    "token " + _fake("sk", "-", "Z" * 24),
    "aws " + _fake("AK", "IA", "ABCDEFGHIJKLMNOP"),
    "blob " + _fake("Ab1", "x" * 20, "Q9z", "k" * 10),
    "routing 021000021 account 123456789012",
])
def test_secrets_are_refused(cli, text):
    code, out, err = cli("remember", text, "--tags", "secrets")
    assert code == 2
    assert "looks like a secret" in err
    assert "REMEMBERED" not in out


def test_safe_lookalikes_are_allowed():
    for text in ("Electric bill autopay from account ending 4421", "Wi-Fi password is on the fridge magnet",
                 "Oil change at 48,200 mi on 2026-11-02", "Call 555-123-4567 for the plumber"):
        assert secret_reason(text) is None, text


def test_exact_duplicate_and_near_duplicate(cli):
    assert cli("remember", "Book club meets the second Wednesday at the library.", "--tags", "bookclub")[0] == 0
    code, _, err = cli("remember", "book club meets the second wednesday at the library", "--tags", "bookclub")
    assert code == 2 and "DUPLICATE" in err
    code, _, err = cli("remember", "Book club meets every second Wednesday at the library.", "--tags", "bookclub")
    assert code == 2 and "NEAR-DUPLICATE" in err
    code, out, _ = cli("remember", "Book club meets every second Wednesday at the library.", "--tags", "bookclub",
                       "--force")
    assert code == 0 and "REMEMBERED" in out


def test_conflict_suggests_supersede(cli):
    cli("remember", "Truck oil change every 7,500 miles.", "--tags", "car", "--entities", "thing:truck")
    code, _, err = cli("remember", "Truck oil change every 5,000 miles.", "--tags", "car", "--entities", "thing:truck")
    assert code == 2 and "CONFLICT" in err and "brain supersede" in err


@pytest.mark.parametrize("args,msg", [
    (["x" * 201, "--tags", "long"], "max 200"),
    (["Fine summary here", "--tags", "misc"], "too broad"),
    (["Fine summary here"], "1-4 narrow tags"),
    (["Fine summary here", "--tags", "a,b,c,d,e"], "1-4 narrow tags"),
    (["Fine summary here", "--tags", "ok", "--entities", "Maria"], "bad entity"),
    (["Fine summary here", "--tags", "ok", "--due", "next week"], "date"),
])
def test_validation(cli, args, msg):
    code, _, err = cli("remember", *args)
    assert code == 2 and msg in err


def test_test_mode_refuses_live_brain(tmp_path, monkeypatch):
    live = tmp_path / "live"
    monkeypatch.setenv("BRAIN_LIVE_DIR", str(live))
    b = Brain(live)
    with pytest.raises(BrainError, match="BRAIN_TEST=1"):
        b.init()
    assert not live.exists()


def test_body_file_and_expand(cli, tmp_path):
    body = tmp_path / "detail.md"
    body.write_text("Full maintenance log.\n")
    code, out, _ = cli("remember", "Furnace serviced in October by Acme HVAC.", "--tags", "furnace", "--body", body)
    fid = out.split()[1]
    code, out, _ = cli("expand", fid)
    assert code == 0 and "Full maintenance log." in out
