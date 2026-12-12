import io
import json
import shutil
import tarfile
from datetime import date, timedelta

from agent_brain import store
from agent_brain.core import Brain

from conftest import CLI


def test_doctor_healthy_brain_has_no_failures(loaded):
    cli, _ = loaded
    cli("test-recall")
    cli("backup")
    code, out, _ = cli("doctor", "--json")
    checks = json.loads(out)
    names = {c["check"] for c in checks}
    assert len(checks) >= 14 and "disk and inode headroom" in names
    fails = [c for c in checks if c["status"] == "FAIL" and c["check"] != "disk and inode headroom"]
    assert not fails, fails


def test_doctor_fails_on_full_disk_without_deleting(cli, monkeypatch):
    monkeypatch.setenv("BRAIN_FAKE_DISK_PCT", "96")
    before = sorted(p.name for p in (cli.root / "data").iterdir())
    code, out, _ = cli("doctor")
    assert code == 3
    assert "FAIL disk and inode headroom" in out and "largest brain files" in out and "nothing was deleted" in out
    assert sorted(p.name for p in (cli.root / "data").iterdir()) == before
    monkeypatch.setenv("BRAIN_FAKE_DISK_PCT", "88")
    _, out, _ = cli("doctor")
    assert "WARN disk and inode headroom" in out


def test_doctor_catches_secret_torn_line_and_stale_index(cli):
    cli("remember", "Gate code is kept in the kitchen drawer.", "--tags", "gate")
    with open(cli.root / "data" / "facts.jsonl", "a") as fh:
        fh.write(json.dumps({"id": "nt-abcdef", "status": "active", "summary": "card 4111 1111 1111 1111",
                             "tags": ["x"], "type": "note"}) + "\n")
        fh.write('{"torn": \n')
    code, out, _ = cli("doctor")
    assert code == 3
    assert "FAIL no secrets stored -- nt-abcdef" in out
    assert "FAIL every JSONL row parses -- 1 torn" in out


def test_reindex_after_deleting_derived_restores_identical_results(loaded):
    cli, _ = loaded
    q = ("q", "truck oil change", "-k", "5")
    before = cli(*q)[1]
    shutil.rmtree(cli.root / "derived")
    code, out, _ = cli("reindex")
    assert code == 0 and out.startswith("REINDEX 47 facts")
    assert cli(*q)[1] == before


def test_compact_expires_merges_rotates_and_vacuums(cli):
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    fid = cli("remember", "Temporary gate code reminder for the party.", "--tags", "party", "--expires",
              yesterday)[1].split()[1]
    b = Brain(cli.root)
    dup = {"id": "nt-d00001", "v": 1, "type": "note", "priority": 2, "created": "2026-01-01T00:00:00+00:00",
           "updated": "2026-01-01T00:00:00+00:00", "tags": ["lawn"], "entities": [],
           "summary": "Lawn service on Thursdays.", "status": "active", "pinned": False}
    store.locked_append(b.facts_path, dup)
    store.locked_append(b.facts_path, dict(dup, id="nt-d00002", created="2026-02-01T00:00:00+00:00"))
    store.locked_append(b.events_path, {"ts": "2025-01-05T10:00:00+00:00", "ev": "turn", "recall_ids": []})
    b.close()
    code, out, _ = cli("compact", "--dry")
    assert "dry run" in out and "expired 1" in out
    code, out, _ = cli("compact")
    assert code == 0 and "expired 1" in out and "dup_merged 1" in out and "events_archived 1" in out
    f = Brain(cli.root).facts()
    assert f[fid]["status"] == "expired"
    assert f["nt-d00001"]["status"] == "superseded" and f["nt-d00002"]["status"] == "active"
    assert list((cli.root / "archive").glob("events-202501.jsonl.gz"))
    assert (cli.root / "derived" / "retention.json").exists()


def test_backup_restore_round_trip(loaded, tmp_path):
    cli, ids = loaded
    q = ("q", "birthday", "-k", "8")
    before_q = cli(*q)[1]
    code, out, err = cli("backup", "--json")
    assert code == 0, err
    info = json.loads(out)
    assert info["verify"]["sha256"] == "ok" and info["verify"]["active"] == info["verify"]["live_active"]
    assert open(info["path"] + ".sha256").read().split()[0] == info["sha256"]
    dest = tmp_path / "restored"
    code, out, err = cli("restore", info["path"], "--to", dest)
    assert code == 0, err
    assert "active=%d" % info["verify"]["active"] in out
    assert CLI(dest)(*q)[1] == before_q
    code, _, err = cli("restore", info["path"], "--to", dest)
    assert code == 2 and "--force" in err
    code, out, _ = cli("restore", info["path"], "--to", dest, "--force")
    assert code == 0 and "safety backup" in out
    code, out, _ = cli("backup", "--verify")
    assert code == 0 and out.startswith("VERIFY OK")


def test_backup_detects_corruption_and_traversal(cli, tmp_path):
    info = json.loads(cli("backup", "--json")[1])
    with open(info["path"], "ab") as fh:
        fh.write(b"junk")
    code, _, err = cli("backup", "--verify", info["path"])
    assert code == 3 and "checksum mismatch" in err
    evil = tmp_path / "brain-20260101-000000.tgz"
    with tarfile.open(evil, "w:gz") as tf:
        data = b"x"
        ti = tarfile.TarInfo("../escape.txt")
        ti.size = len(data)
        tf.addfile(ti, io.BytesIO(data))
    import hashlib
    (tmp_path / (evil.name + ".sha256")).write_text(hashlib.sha256(evil.read_bytes()).hexdigest() + "  x\n")
    code, _, err = cli("restore", evil, "--to", tmp_path / "evil-dest")
    assert code == 3 and "unsafe path" in err
    assert not (tmp_path / "escape.txt").exists()


def test_unknown_command_prints_usage_not_traceback(cli):
    code, out, err = cli("frobnicate")
    assert code == 2 and "usage: brain" in err and "Traceback" not in err
