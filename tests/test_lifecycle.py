import json
from datetime import date, timedelta

from agent_brain.core import Brain


def _id(out):
    return out.split()[1]


def test_supersede_hides_old_and_keeps_history(cli):
    old = _id(cli("remember", "Truck oil change every 5,000 miles.", "--tags", "car", "--entities", "thing:truck")[1])
    code, out, err = cli("supersede", old, "Truck oil change every 7,500 miles.")
    assert code == 0, err
    assert out.startswith("SUPERSEDED %s -> REMEMBERED nt-" % old)
    new = out.split()[-1]
    b = Brain(cli.root)
    f = b.facts()
    assert f[old]["status"] == "superseded" and f[old]["superseded_by"] == new
    assert f[new]["supersedes"] == old and f[new]["entities"] == ["thing:truck"]
    _, out, _ = cli("turn", "truck oil change", "--tid", "t1")
    assert new in out and old not in out
    _, out, _ = cli("turn", "truck oil change", "--tid", "t1", "--history", "--peek")
    assert old in out
    _, out, _ = cli("expand", new)
    assert "replaces %s" % old in out
    code, _, err = cli("supersede", old, "again")
    assert code == 2 and "already superseded" in err


def test_forget_and_purge(cli):
    fid = _id(cli("remember", "Likes jazz on Friday nights.", "--tags", "music")[1])
    code, _, err = cli("forget", fid, "--why", "")
    assert code == 2
    code, out, _ = cli("forget", fid, "--why", "owner asked to forget it")
    assert out.strip() == "FORGOTTEN %s" % fid
    _, out, _ = cli("turn", "jazz friday", "--tid", "t2")
    assert fid not in out
    _, out, _ = cli("expand", fid)
    assert "FORGOTTEN" in out
    code, out, _ = cli("forget", fid, "--why", "owner: delete it completely", "--purge")
    assert out.strip() == "PURGED %s" % fid
    raw = (cli.root / "data" / "facts.jsonl").read_text()
    assert fid not in raw and "jazz" not in raw


def test_commitments_due_done_redate(cli):
    today = date.today()
    a = _id(cli("remember", "Renew car registration online", "--type", "commitment", "--tags", "registration",
                "--due", today.isoformat())[1])
    b = _id(cli("remember", "Replace furnace filter", "--type", "commitment", "--tags", "furnace",
                "--due", (today - timedelta(days=2)).isoformat())[1])
    _, out, _ = cli("due")
    assert "%s OVERDUE 2d" % b in out and "%s TODAY" % a in out
    _, out, _ = cli("turn", "hello there", "--tid", "t3")
    assert out.count("DUE:") == 1 and a in out and b in out
    assert cli("done", a, "--evidence", "")[0] == 2
    assert cli("done", a, "--evidence", "DMV receipt emailed")[0] == 0
    code, _, err = cli("redate", b, (today + timedelta(days=3)).isoformat(), "--why", "")
    assert code == 2
    assert cli("redate", b, (today + timedelta(days=3)).isoformat(), "--why", "filter on backorder")[0] == 0
    _, out, _ = cli("due", "--days", "7")
    assert a not in out and "%s in 3d" % b in out


def test_guards_limits(cli):
    _, out, _ = cli("guard")
    assert "1." in out
    code, _, err = cli("guard", "add", " ".join(["word"] * 13))
    assert code == 2 and "12 words" in err
    cli("guard", "rm", "3")
    assert cli("guard", "add", "Times in Pacific.")[0] == 0
    code, _, err = cli("guard", "add", "Another fairly long guard sentence about many things here")
    assert code == 2 and "tokens" in err


def test_rejected_registry_prints_outside_cap(cli):
    code, out, _ = cli("reject", "quick-lube chain on 5th St", "--why", "they overfilled the oil",
                       "--keywords", "quick-lube,quick lube")
    assert out.startswith("REJECTED rj-")
    _, out, _ = cli("turn", "should I take the truck to the quick lube place?", "--tid", "t4", "--max-tokens", "20")
    assert "REJECTED BEFORE: rj-" in out and "overfilled" in out


def test_draft_is_recallable(cli, tmp_path):
    f = tmp_path / "xmas.md"
    f.write_text("# Christmas gift list for the grandkids\n- Lego\n")
    code, out, _ = cli("draft", "xmas-list", f)
    assert out.startswith("DRAFTED dr-")
    did = out.split()[1]
    _, out, _ = cli("turn", "where is the christmas gift list?", "--tid", "t5")
    assert did in out
    _, out, _ = cli("expand", did)
    assert "xmas.md" in out


def test_asks_deliver_cite_and_stats(cli):
    fid = _id(cli("remember", "Plumber is Ace Plumbing on 3rd Ave.", "--tags", "plumber")[1])
    cli("turn", "find me the plumber", "--tid", "t10")
    cli("turn", "find me the plumber", "--tid", "t10")
    asks = [json.loads(l) for l in (cli.root / "data" / "asks.jsonl").read_text().splitlines()]
    assert len(asks) == 1, "same turn must not double-log"
    _, out, _ = cli("asks", "--open")
    assert "t10" in out
    cli("deliver", "t10", "--evidence", "sent the plumber's number")
    _, out, _ = cli("asks", "--open")
    assert "t10" not in out
    code, out, _ = cli("cite", fid, "--tid", "t10")
    assert code == 0 and "not recalled" not in out
    code, _, err = cli("cite", "nt-ffffff", "--tid", "t10")
    assert code == 2 and "unknown id" in err
    code, out, _ = cli("stats", "--json")
    st = json.loads(out)
    assert st["turns"] == 2 and st["remembered"] == 1


def test_molt_writes_snapshot(cli):
    cli("turn", "plan the reunion", "--tid", "t20")
    code, out, _ = cli("molt")
    assert code == 0 and out.startswith("MOLT dr-")
    path = out.split()[2]
    assert "plan the reunion" in open(path).read()


def test_harvest_apply_tally_and_review(cli, tmp_path):
    rows = [
        {"summary": "Maria (daughter) birthday May 3.", "type": "person", "tags": ["birthday"],
         "entities": ["person:maria"], "created": "2026-09-14", "source": "memory"},
        {"summary": "Maria (daughter) birthday May 3.", "type": "person", "tags": ["birthday"],
         "entities": ["person:maria"]},
        {"summary": "Maria (daughter) birthday May 5.", "type": "person", "tags": ["birthday"],
         "entities": ["person:maria"]},
        {"summary": "password: hunter2", "tags": ["login"]},
        {"summary": "no tags here"},
    ]
    f = tmp_path / "h.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
    code, out, _ = cli("harvest", "apply", f, "--dry")
    assert "(dry run)" in out
    code, out, _ = cli("harvest", "apply", f)
    assert "5 raw -> 1 facts (1 dupes, 1 conflicts" in out and "1 secrets refused" in out and "1 unparseable" in out
    sheet = out.split("review sheet: ")[1].strip()
    text = open(sheet).read()
    assert "May 5" in text and "hunter2" not in text
    b = Brain(cli.root)
    assert b.active_facts()[0]["created"] == "2026-09-14"
