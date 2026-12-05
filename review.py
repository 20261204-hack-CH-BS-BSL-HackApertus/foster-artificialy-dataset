"""Record page-backed human field reviews alongside the private training corpus."""

import argparse
import json
import math
import os
import re
import sqlite3
import stat
import tempfile
from contextlib import closing
from pathlib import Path


APPLICATION_ID = 0x46525631
SCHEMA = """
CREATE TABLE reviews (
    dataset TEXT NOT NULL, source_id TEXT NOT NULL, field TEXT NOT NULL,
    revision INTEGER NOT NULL, request_id TEXT NOT NULL UNIQUE, payload TEXT NOT NULL,
    created_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    PRIMARY KEY (dataset, source_id, field, revision)
)
"""


def bounded_text(value, limit, label):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or not value.isprintable():
        raise ValueError(f"Invalid {label}.")
    return value


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def queue_item(args):
    key = (args.source_sha256, args.source_id, args.field)
    if not re.fullmatch(r"[0-9a-f]{64}", args.source_sha256):
        raise ValueError("Expected the SHA-256 fingerprint of the input training CSV.")
    found = None
    with args.queue.open(encoding="utf-8") as lines:
        for line in lines:
            item = json.loads(line)
            if not isinstance(item, dict):
                raise ValueError("Invalid review queue record.")
            if (item.get("source_sha256"), item.get("source_id"), item.get("field")) == key:
                if found is not None:
                    raise ValueError("Ambiguous target in review queue.")
                found = {name: item[name] for name in ("split", "field", "printed", "reason", "pdf")}
    if found is None:
        raise ValueError("Target absent from this review queue.")
    return key, found


def review_input(args, item):
    if not (0 <= args.expected_revision < 2**63 - 1) or not (1 <= args.page <= 100000):
        raise ValueError("Expected a nonnegative revision and a one-based page.")
    if bool(args.value_json is not None) != (args.action == "correction"):
        raise ValueError("Supply --value-json exactly when recording a correction.")
    value = json.loads(args.value_json) if args.action == "correction" else item["printed"]
    if value is not None:
        if item["field"] in {"total", "subtotal"}:
            if type(value) not in {int, float} or not math.isfinite(value):
                raise ValueError("Expected a finite amount or null.")
        else:
            bounded_text(value, 2048, "printed text")
    if args.action == "correction" and encode(value) == encode(item["printed"]):
        raise ValueError("A correction must change the printed value.")
    return {
        "original": item, "value": value, "action": args.action, "page": args.page,
        "operator": bounded_text(args.operator, 128, "operator"),
        "evidence": bounded_text(args.evidence, 2048, "page evidence"),
        "expected_revision": args.expected_revision,
    }


def initialize_database(path):
    fd, temporary = tempfile.mkstemp(prefix=".review-", suffix=".sqlite", dir=path.parent)
    os.close(fd)
    try:
        with closing(sqlite3.connect(temporary)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(SCHEMA)
            db.execute(f"PRAGMA application_id={APPLICATION_ID}")
        try:
            os.link(temporary, path)
        except FileExistsError:
            # A concurrent first review atomically published its initialized file.
            pass
    finally:
        os.unlink(temporary)


def open_database(path, write):
    if write and not path.exists():
        initialize_database(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise ValueError("Select a private regular review database with owner-only permissions.")
    mode = "rw" if write else "ro"
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=" + mode, uri=True, timeout=15)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            raise ValueError("The selected file is not a Foster review database.")
        return db
    except BaseException:
        db.close()
        raise


def record(db, key, args, payload):
    request_id = bounded_text(args.request_id, 128, "request ID")
    serialized = encode(payload)
    with db:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute("SELECT dataset,source_id,field,payload,revision FROM reviews WHERE request_id=?",
                              (request_id,)).fetchone()
        if previous:
            if (*key, serialized) != previous[:4]:
                raise ValueError("Request ID already used for different evidence.")
            return {"revision": previous[4], "replayed": True}
        current = db.execute("SELECT revision,payload FROM reviews WHERE dataset=? AND source_id=? AND field=? "
                             "ORDER BY revision DESC LIMIT 1", key).fetchone()
        revision = current[0] if current else 0
        if revision != args.expected_revision:
            raise ValueError("Stale revision. Read the history before submitting a new review.")
        if current and json.loads(current[1])["original"] != payload["original"]:
            raise ValueError("Queue evidence changed for this source fingerprint.")
        db.execute("INSERT INTO reviews(dataset,source_id,field,revision,request_id,payload) VALUES(?,?,?,?,?,?)",
                   (*key, revision + 1, request_id, serialized))
    return {"revision": revision + 1, "replayed": False}


def run(args):
    key, item = queue_item(args)
    if args.action_command == "append":
        payload = review_input(args, item)
        with closing(open_database(args.database, True)) as db:
            return record(db, key, args, payload)
    if not args.database.exists() and not args.database.is_symlink():
        return []
    with closing(open_database(args.database, False)) as db:
        rows = db.execute("SELECT revision,created_utc,request_id,payload FROM reviews "
                          "WHERE dataset=? AND source_id=? AND field=? ORDER BY revision", key)
        return [dict(revision=r, created_utc=t, request_id=i, **json.loads(p)) for r, t, i, p in rows]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", required=True, type=Path)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--source-sha256", required=True)
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--field", required=True)
    commands = parser.add_subparsers(dest="action_command", required=True)
    commands.add_parser("list")
    append = commands.add_parser("append")
    append.add_argument("--expected-revision", required=True, type=int)
    append.add_argument("--request-id", required=True)
    append.add_argument("--operator", required=True)
    append.add_argument("--page", required=True, type=int)
    append.add_argument("--evidence", required=True)
    append.add_argument("--action", required=True, choices=["confirmed-as-printed", "correction"])
    append.add_argument("--value-json", help="A JSON scalar or null, preserving the printed field type.")
    try:
        print(encode(run(parser.parse_args())))
    except (ValueError, KeyError, OSError, sqlite3.Error, OverflowError) as exc:
        parser.exit(2, f"Review failed: {exc}\n")


if __name__ == "__main__":
    main()
