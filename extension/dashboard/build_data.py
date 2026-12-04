"""Embed the local generated datasets so the dashboard opens without a server."""

import argparse
import sys
import csv
import json
import shutil
import tempfile
import uuid
from contextlib import contextmanager
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
UI_FILES = ("index.html", "app.js", "style.css")
UI_SOURCE = HERE
if __package__ in (None, ""):
    sys.path.insert(0, str(HERE.parents[1]))
from voip.config import OUTCOMES, clock_zone
from voip.domain import FIELDS, iso_utc
from voip.publication import (
    CONFERENCE_SCHEMA_VERSION, SCHEMA_VERSION, TRACE_EXPORT, current_snapshot, digest, manifest_files,
    published_identity, read_conference_tables, staging_directory,
)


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


def millis(stamp):
    return round(datetime.fromisoformat(stamp).timestamp() * 1000)


def legacy_meetings(rows):
    context = {c["session_id"]: c for c in rows["context"]}
    meetings = {}
    for row in rows["sessions"]:
        sid = row["session_id"]
        end = row["duration_ms"]
        answered = row["call_outcome"] == "answered"
        early = int(context[sid].get("early_media_duration_ms") or 0)
        answer = end - row["media_duration_ms"] + early if answered else None
        lanes = [dict(user=row[role + "_id"], role=role, spans=[dict(start=answer, end=end)])
                 for role in ("caller", "callee")] if answered else []
        meetings[sid] = dict(kind="two_party", answer=answer, mcu=None, end=end, lanes=lanes,
                             unique=len(lanes), peak=len(lanes), paths=[], decision=None)
    return meetings


def speech_overlay(spurts, start, end):
    # Exact offsets for sparse intervals. Dense intervals have bounded resolution even
    # when the configured speaking rate or duration increases by orders of magnitude.
    if len(spurts) <= 32:
        return {"talk": spurts}
    bins = [0] * 96
    duration = end - start
    for left, right in spurts:
        a, b = (left-start)*96, (right-start)*96
        for i in range(a//duration, (b-1)//duration+1):
            bins[i] += min(b, (i+1)*duration) - max(a, i*duration)
    return {"density": [round(100 * value/duration) for value in bins]}


def conference_meetings(tables, context=()):
    meetings, origins, endpoints = {}, {}, {}
    queued = {r["session_id"] for r in context if r.get("queue_status")}
    changes = defaultdict(Counter)
    for row in tables["sessions_v2"]:
        sid = row["session_id"]
        origin = origins[sid] = millis(row["start_time"])
        meetings[sid] = dict(kind=row["session_kind"], end=row["duration_ms"],
            answer=millis(row["answer_time"])-origin if row["answer_time"] else None,
            mcu=millis(row["mcu_start_time"])-origin if row["mcu_start_time"] else None,
            lanes=[], unique=0, peak=0, paths=[], decision=None)
    for p in tables["participants"]:
        sid = p["session_id"]
        origin, meeting = origins[sid], meetings[sid]
        endpoints[p["participant_id"]] = p["user_id"] if p["user_id"] is not None else "MCU_BRIDGE"
        if not p["attendance_intervals"]:
            continue
        speech = defaultdict(list)
        for t in p["talk_spurts"]:
            speech[t["interval_index"]].append([millis(t["start_time"])-origin, millis(t["end_time"])-origin])
        spans = []
        for span in p["attendance_intervals"]:
            start, end = millis(span["joined_at"])-origin, millis(span["left_at"])-origin
            spans.append(dict(start=start, end=end, **speech_overlay(speech[span["interval_index"]], start, end)))
            if p["user_id"] is not None:
                changes[sid][start] += 1
                changes[sid][end] -= 1
        meeting["lanes"].append(dict(user=p["user_id"], role=p["session_role"], spans=spans))
        meeting["unique"] += int(p["user_id"] is not None)
    for sid, ticks in changes.items():
        current = 0
        for tick in sorted(ticks):
            current += ticks[tick]
            meetings[sid]["peak"] = max(meetings[sid]["peak"], current)
    for stream in tables["media_streams"]:
        sender = endpoints[stream["sender_participant_id"]]
        if stream["phase"] == "early" and stream["session_id"] in queued:
            sender = "QUEUE_ANNOUNCEMENT"
        meetings[stream["session_id"]]["paths"].append(dict(
            sender=sender, receiver=endpoints[stream["receiver_participant_id"]],
            kind=stream["path_kind"], codec=stream["codec"], network=stream["network_profile_id"],
            ms=millis(stream["end_time"])-millis(stream["start_time"]), sent=stream["sent_packet_count"],
            received=stream["received_packet_count"], lost=stream["network_lost_packet_count"],
            late=stream["late_discard_count"], jitter=stream["receiver_jitter_ms"]))
    for d in tables["conference_decisions"]:
        meetings[d["session_id"]]["decision"] = d["decision"]
    return meetings


def bundle(enterprise_root=None, support_root=None):
    data = []
    for slug, name, root in (("enterprise", "Enterprise", enterprise_root),
                             ("customer-support", "Customer Support", support_root)):
        try:
            data.append(load_scenario(slug, name, root, compact=True))
        except (OSError, TypeError, ValueError, KeyError) as error:
            raise ValueError(f"Dashboard slot {slug!r}: {error}") from error
    all_v1 = all(item["provenance"]["schema_version"] == SCHEMA_VERSION for item in data)
    if enterprise_root is None and support_root is None and not all_v1:
        raise ValueError("The default dashboard requires two v1 samples. Select custom roots for v2.")
    if all_v1:
        # The frozen v1/v1 wire format is normalized on load by app.js.
        for item in data:
            del item["meetings"]
    return "window.VOIP_DATA = " + json.dumps(data, separators=(",", ":")) + ";\n"


@contextmanager
def dashboard_snapshot(root, slug):
    # Git ships the two flat v1 samples. Live publications use immutable runs.
    if root.resolve() != (HERE.parent / "sample" / slug).resolve() or (root / "runs").exists():
        yield current_snapshot(root)
        return
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("schema_version") != SCHEMA_VERSION or manifest.get("scenario_id") != slug:
        raise ValueError("Invalid packaged v1 sample identity")
    uuid.UUID(hex=manifest["run_id"])
    with tempfile.TemporaryDirectory() as directory:
        snapshot = Path(directory)
        for filename in manifest_files(manifest):
            shutil.copyfile(root / filename, snapshot / filename)
        yield manifest, snapshot


def load_scenario(slug, name, root=None, *, compact=False):
    root = root or HERE.parent / "sample" / slug
    with dashboard_snapshot(root, slug) as (manifest, snapshot):
        return scenario_data(slug, name, root, manifest, snapshot, compact)


def scenario_data(slug, name, root, manifest, snapshot, compact):
    run_id = manifest["run_id"]
    for filename, checksum in manifest["files"].items():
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
    rows = dashboard_rows(snapshot)
    if manifest["schema_version"] == CONFERENCE_SCHEMA_VERSION:
        tables = read_conference_tables(snapshot, manifest, rows["sessions"], rows["users"])
        rows.update(meetings=conference_meetings(tables, rows["context"]), schema_version=CONFERENCE_SCHEMA_VERSION,
                    traced=manifest["trace_enabled"])
        if not compact:
            rows.update(tables)
    else:
        rows["meetings"] = legacy_meetings(rows)
    report = json.loads((snapshot / "validation.json").read_text(encoding="utf-8"))
    criteria = report.get("configured_vs_observed")
    counts = None
    if criteria is not None:
        statuses = Counter(check["status"] for check in criteria.values())
        known = ("pass", "insufficient_sample", "review", "inapplicable")
        if statuses.keys() - set(known):
            raise ValueError("Unknown configured_vs_observed status in validation.json")
        counts = {status: statuses[status] for status in known}
    provenance = dict(schema_version=manifest["schema_version"], seed=manifest["seed"],
                      traced=TRACE_EXPORT in manifest["files"], structural_status=report.get("structural_status"),
                      checks=counts)
    return {"id": slug, "name": name, "run_id": run_id, "provenance": provenance, **rows,
            "peak": peak, "timezone": timezone}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--enterprise-root", type=Path)
    parser.add_argument("--customer-support-root", type=Path)
    args = parser.parse_args()
    try:
        content = bundle(args.enterprise_root, args.customer_support_root)
    except ValueError as error:
        parser.error(str(error))
    custom = args.enterprise_root is not None or args.customer_support_root is not None
    destination = HERE / "local" if custom else HERE
    target = destination / "data.js"
    if args.check:
        if not target.is_file() or target.read_text(encoding="utf-8") != content:
            parser.exit(1, "Dashboard data is out of date.\n")
        if custom and any(not (destination / name).is_file() or digest(destination / name) != digest(UI_SOURCE / name)
                          for name in UI_FILES):
            parser.exit(1, "Local dashboard assets are out of date.\n")
        return
    destination.mkdir(parents=True, exist_ok=True)
    with staging_directory(destination) as stage:
        temp = stage / target.name
        temp.write_text(content, encoding="utf-8")
        if custom:
            for name in UI_FILES:
                shutil.copyfile(UI_SOURCE / name, stage / name)
                (stage / name).replace(destination / name)
        temp.replace(target)
    print(f"Dashboard: {destination / 'index.html'}")


if __name__ == "__main__":
    main()
