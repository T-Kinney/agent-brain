"""Append-only JSONL storage with file locks and atomic whole-file writes."""
import fcntl
import json
import os


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


class _Lock:
    def __init__(self, path):
        self.path = str(path) + ".lock"

    def __enter__(self):
        self.fh = open(self.path, "a")
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def locked_append(path, obj, durable=True):
    """Append one JSON row with a single write() under an exclusive lock (never a torn line)."""
    line = (dumps(obj) + "\n").encode("utf-8")
    if b"\n" in line[:-1]:
        raise ValueError("row would contain a raw newline")
    os.makedirs(os.path.dirname(str(path)) or ".", exist_ok=True)
    with _Lock(path):
        fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            if os.write(fd, line) != len(line):
                raise OSError("short write")
            if durable:
                os.fsync(fd)
        finally:
            os.close(fd)


def read_rows(path):
    """Return (rows, bad_line_count).

    Unparseable, truncated and undecodable lines are skipped one at a time.
    A single bad line (for example a JSONL row cut short when the disk filled)
    never raises and never hides the rest of the file.
    """
    rows, bad = [], 0
    try:
        raw = open(str(path), "rb")
    except FileNotFoundError:
        return rows, 0
    with raw:
        for bline in raw:
            try:
                line = bline.decode("utf-8").strip()
            except UnicodeDecodeError:
                bad += 1
                continue
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if isinstance(obj, dict):
                rows.append(obj)
            else:
                bad += 1
    return rows, bad


def latest(rows, key="id"):
    """Latest row per id wins."""
    out = {}
    for row in rows:
        if key in row:
            out[row[key]] = row
    return out


def atomic_write(path, text):
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, str(path))


def atomic_write_json(path, data):
    atomic_write(path, json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True) + "\n")


def drop_ids(path, ids):
    """Atomically rewrite a JSONL file without the rows for ids (privacy purge). Keeps unparseable lines."""
    ids = set(ids)
    with _Lock(path):
        kept, removed = [], 0
        with open(str(path), encoding="utf-8") as fh:
            for line in fh:
                try:
                    obj = json.loads(line)
                except ValueError:
                    kept.append(line)
                    continue
                if isinstance(obj, dict) and obj.get("id") in ids:
                    removed += 1
                    continue
                kept.append(line)
        atomic_write(path, "".join(kept))
    return removed


def rewrite_rows(path, rows):
    with _Lock(path):
        atomic_write(path, "".join(dumps(r) + "\n" for r in rows))
