import json
import multiprocessing as mp

from agent_brain import store


def _writer(path, i):
    store.locked_append(path, {"id": "row-%d" % i, "pad": "x" * 3000})


def test_fifty_parallel_appends_never_tear(tmp_path):
    path = str(tmp_path / "rows.jsonl")
    ctx = mp.get_context("fork")
    procs = [ctx.Process(target=_writer, args=(path, i)) for i in range(50)]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    rows, bad = store.read_rows(path)
    assert bad == 0
    assert len(rows) == 50
    assert len({r["id"] for r in rows}) == 50


def test_latest_row_wins_and_torn_lines_are_skipped(tmp_path):
    path = tmp_path / "f.jsonl"
    store.locked_append(path, {"id": "a", "v": 1})
    store.locked_append(path, {"id": "a", "v": 2})
    with open(path, "a") as fh:
        fh.write('{"id": "b", "v"\n')
    rows, bad = store.read_rows(path)
    assert bad == 1
    assert store.latest(rows)["a"]["v"] == 2


def test_atomic_json_write_leaves_no_temp(tmp_path):
    path = tmp_path / "m.json"
    store.atomic_write_json(path, {"k": [1, 2]})
    assert json.loads(path.read_text()) == {"k": [1, 2]}
    assert [p.name for p in tmp_path.iterdir()] == ["m.json"]


def test_drop_ids_keeps_other_rows(tmp_path):
    path = tmp_path / "f.jsonl"
    for i in range(3):
        store.locked_append(path, {"id": "x%d" % i})
    assert store.drop_ids(path, ["x1"]) == 1
    assert [r["id"] for r in store.read_rows(path)[0]] == ["x0", "x2"]
