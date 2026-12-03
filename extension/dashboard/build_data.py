"""Embed the local generated datasets so the dashboard opens without a server."""

import argparse
import sys
import uuid
import csv
import json
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
if __package__ in (None, ""):
    sys.path.insert(0, str(HERE.parents[1]))
from voip.config import OUTCOMES, clock_zone
from voip.domain import FIELDS, iso_utc
from voip.publication import FLAT_EXPORTS, SCHEMA_VERSION, digest, published_identity, staging_directory


def table(path, required, forbidden=()):
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        columns = reader.fieldnames or []
        if missing := required - set(columns):
            raise ValueError(f"{path.name} missing columns: {', '.join(sorted(missing))}")
        if len(columns) != len(set(columns)):
            raise ValueError(f"{path.name} has duplicate columns")
        if overlap := set(columns).intersection(forbidden):
            raise ValueError(f"{path.name} shadows session fields: {', '.join(sorted(overlap))}")
        rows = list(reader)
        for line, row in enumerate(rows, start=2):
            if None in row or None in row.values():
                raise ValueError(f"{path.name} row {line} does not match its header")
        return rows


def index_rows(rows, key, filename):
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{filename} must contain a nonempty list of rows")
    index = {}
    for number, row in enumerate(rows, start=1):
        uid = row.get(key) if isinstance(row, dict) else None
        if not isinstance(uid, str) or not uid.strip():
            raise ValueError(f"{filename} record {number} missing a valid {key}")
        if uid in index:
            raise ValueError(f"{filename} has duplicate {key} {uid!r}")
        index[uid] = row
    return index


def dashboard_rows(snapshot):
    users = table(snapshot / "users.csv", {"user_id", "role", "user_type", "department", "community"})
    context = table(snapshot / "session_context.csv",
                    {"session_id", "category", "reporting_relation", "queue_status"},
                    forbidden=set(FIELDS) - {"session_id"})
    sessions = json.loads((snapshot / "sessions.json").read_text(encoding="utf-8"))
    roster = index_rows(users, "user_id", "users.csv")
    metadata = index_rows(context, "session_id", "session_context.csv")
    attempts = index_rows(sessions, "session_id", "sessions.json")
    for uid, row in roster.items():
        if not row["role"].strip() or row["user_type"] not in {"internal", "external"}:
            raise ValueError(f"users.csv has invalid role or user_type for {uid!r}")
    for uid, row in attempts.items():
        if missing := set(FIELDS) - row.keys():
            raise ValueError(f"sessions.json record {uid!r} missing fields: {', '.join(sorted(missing))}")
        if uid not in metadata:
            raise ValueError(f"session_context.csv has no row for session {uid!r}")
        for endpoint in ("caller_id", "callee_id"):
            value = row[endpoint]
            if not isinstance(value, str) or value not in roster:
                raise ValueError(f"sessions.json record {uid!r} has unknown {endpoint} {value!r}")
        try:
            start = datetime.fromisoformat(row["start_time"])
            if start.tzinfo is None or iso_utc(start) != row["start_time"]:
                raise ValueError("Expected canonical UTC timestamp")
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError(f"sessions.json record {uid!r} has invalid start_time") from error
        if (type(row["duration_ms"]) is not int or row["duration_ms"] <= 0
                or row["call_outcome"] not in OUTCOMES):
            raise ValueError(f"sessions.json record {uid!r} has invalid duration or outcome")
    for uid, row in metadata.items():
        if uid not in attempts:
            raise ValueError(f"session_context.csv has no matching session for {uid!r}")
        if (not row["category"].strip() or not row["reporting_relation"].strip()
                or row["queue_status"] not in ("", "served", "abandoned")):
            raise ValueError(f"session_context.csv has invalid chart fields for {uid!r}")
    return {"users": users, "sessions": sessions, "context": context}


def bundle():
    data = []
    for slug, name in (("enterprise", "Enterprise"), ("customer-support", "Customer Support")):
        try:
            data.append(load_scenario(slug, name))
        except (OSError, TypeError, ValueError, KeyError) as error:
            raise ValueError(f"Dashboard slot {slug!r}: {error}") from error
    return "window.VOIP_DATA = " + json.dumps(data, separators=(",", ":")) + ";\n"


def load_scenario(slug, name):
    root = HERE.parent / "sample" / slug
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"manifest.json requires schema_version {SCHEMA_VERSION!r}")
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise ValueError("manifest.json requires a file checksum map")
    if missing := FLAT_EXPORTS - files.keys():
        raise ValueError(f"manifest.json missing file checksums: {', '.join(sorted(missing))}")
    run_id = manifest.get("run_id")
    if not isinstance(run_id, str):
        raise ValueError("manifest.json requires a run_id")
    snapshot = root / "runs" / uuid.UUID(hex=run_id).hex
    if json.loads((snapshot / "manifest.json").read_text(encoding="utf-8")) != manifest:
        raise ValueError("Inconsistent manifest.json in snapshot")
    for filename, checksum in files.items():
        if Path(filename).name != filename or filename in ("", ".", ".."):
            raise ValueError(f"Invalid manifest filename {filename!r}")
        if digest(snapshot / filename) != checksum:
            raise ValueError(f"Checksum mismatch for {filename}")
    identity = published_identity(root, manifest)
    if identity != slug:
        raise ValueError(f"Destination contains scenario {identity!r}")
    timezone = manifest["timezone"]
    peak = manifest["peak_hours"]
    clock_zone(timezone)
    if not isinstance(peak, list) or any(type(hour) is not int or not 0 <= hour <= 23 for hour in peak):
        raise ValueError("manifest.json has invalid peak_hours")
    return {"id": slug, "name": name, "run_id": run_id, **dashboard_rows(snapshot),
            "peak": peak, "timezone": timezone}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        content = bundle()
    except ValueError as error:
        parser.error(str(error))
    target = HERE / "data.js"
    if args.check:
        if target.read_text(encoding="utf-8") != content:
            parser.exit(1, "Dashboard data is out of date.\n")
        return
    with staging_directory(HERE) as stage:
        temp = stage / target.name
        temp.write_text(content, encoding="utf-8")
        temp.replace(target)


if __name__ == "__main__":
    main()
