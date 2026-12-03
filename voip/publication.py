"""Publish a verified immutable run and refresh the legacy flat export paths."""

import csv
import hashlib
import json
import os
import platform
import shutil
import uuid
from contextlib import contextmanager

from .config import ROOT, conference_settings
from .domain import V2_TABLES, direct_sidecars, validate_sidecars

SAMPLE_ROOT = ROOT / "extension" / "sample"
DASHBOARD_IDS = ("enterprise", "customer-support")

GENERATOR_VERSION = "2.1"
SCHEMA_VERSION = "phase1-18/v1"
CONFERENCE_SCHEMA_VERSION = "phase2-conference/v2"
V2_METADATA = {"attempt_projection_schema": SCHEMA_VERSION, "authoritative_sessions": "sessions_v2.json",
               "topology_model": "audio_mcu/v1"}
FLAT_EXPORTS = {"users.csv", "sessions.csv", "sessions.json", "session_context.csv", "validation.json"}
TRACE_EXPORT = "media_trace.jsonl"


def manifest_files(manifest):
    version = manifest.get("schema_version") if isinstance(manifest, dict) else None
    required = FLAT_EXPORTS
    if version == CONFERENCE_SCHEMA_VERSION:
        required = required | {name + ".json" for name in V2_TABLES}
        if any(manifest.get(k) != value for k, value in V2_METADATA.items()):
            raise ValueError("Invalid v2 manifest contract")
        networks = manifest.get("effective_network_profiles")
        if not isinstance(networks, dict) or "default" not in networks:
            raise ValueError("Missing effective_network_profiles")
    elif version != SCHEMA_VERSION:
        raise ValueError(f"Unknown manifest schema_version {version!r}")
    files = manifest.get("files")
    if not isinstance(files, dict) or not required <= files.keys() <= required | {TRACE_EXPORT}:
        raise ValueError("Invalid manifest file set or missing file checksums")
    if version == CONFERENCE_SCHEMA_VERSION and manifest.get("trace_enabled") is not (TRACE_EXPORT in files):
        raise ValueError("Inconsistent trace_enabled in v2 manifest")
    return files


def current_snapshot(root):
    """Resolve one committed run; subsequent reads use the immutable snapshot."""
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    files = manifest_files(manifest)
    run_id = manifest.get("run_id")
    if not isinstance(run_id, str):
        raise ValueError("manifest.json requires a run_id")
    snapshot = root / "runs" / uuid.UUID(hex=run_id).hex
    if json.loads((snapshot / "manifest.json").read_text(encoding="utf-8")) != manifest:
        raise ValueError("Inconsistent manifest.json in snapshot")
    if {p.name for p in snapshot.iterdir()} != files.keys() | {"manifest.json"}:
        raise ValueError("Snapshot file set differs from manifest")
    return manifest, snapshot


def read_conference_tables(snapshot, manifest, sessions, users):
    tables = {name: json.loads((snapshot / f"{name}.json").read_text(encoding="utf-8")) for name in V2_TABLES}
    return validate_sidecars(tables, sessions, users, manifest["effective_network_profiles"], manifest["trace_enabled"])


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def legacy_identity(org, queue, hierarchy):
    if queue:
        return "customer-support"
    if hierarchy:
        return "enterprise"
    return {"Enterprise": "baseline-enterprise", "Service Desk": "baseline-customer-support"}.get(
        org, f"custom:{org}")


def published_identity(root, manifest):
    """Read ownership from the manifest, or authenticated diagnostics for older snapshots."""
    if "scenario_id" in manifest:
        return manifest["scenario_id"]
    run_id = uuid.UUID(hex=manifest["run_id"]).hex
    path = root / "runs" / run_id / "validation.json"
    if digest(path) != manifest["files"].get("validation.json"):
        raise ValueError(f"Cannot establish legacy scenario identity at {root}")
    report = json.loads(path.read_text(encoding="utf-8"))
    return legacy_identity(report["scenario"], "queue" in report, "reporting_relations" in report)


def check_destination(root, scenario_id):
    for expected in DASHBOARD_IDS:
        if root.resolve() == (SAMPLE_ROOT / expected).resolve() and scenario_id != expected:
            raise ValueError(f"{root} requires scenario_id {expected!r}, got {scenario_id!r}")


def config_hash(value):
    data = json.dumps(value, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


@contextmanager
def staging_directory(parent):
    # Use ordinary directory creation so published files inherit the output
    # tree's ACL on Windows and respect the producer's umask on POSIX.
    stage = parent / f".stage-{uuid.uuid4().hex}"
    stage.mkdir()
    try:
        yield stage
    finally:
        shutil.rmtree(stage)


@contextmanager
def publication_lock(root):
    with (root / ".publish.lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            lock.seek(0)
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(value, ensure_ascii=False)
                             if isinstance(value, (bool, list)) else value for key, value in row.items()})


def replace_flat_exports(root, prepared, files):
    for name in files:
        (prepared / name).replace(root / name)
    if TRACE_EXPORT not in files:
        (root / TRACE_EXPORT).unlink(missing_ok=True)


def repair_exports(root):
    """Restore the compatibility files from the committed snapshot."""
    if not root.is_dir():
        raise ValueError(f"No publication directory at {root}")
    with publication_lock(root):
        manifest, snapshot = current_snapshot(root)
        run_id, files = manifest["run_id"], manifest["files"]
        with staging_directory(root) as prepared:
            for name, checksum in files.items():
                target = prepared / name
                shutil.copyfile(snapshot / name, target)
                if digest(target) != checksum:
                    raise ValueError(f"Checksum mismatch for {run_id}/{name}")
            if manifest["schema_version"] == CONFERENCE_SCHEMA_VERSION:
                sessions = json.loads((prepared / "sessions.json").read_text(encoding="utf-8"))
                with (prepared / "users.csv").open(encoding="utf-8", newline="") as roster:
                    read_conference_tables(prepared, manifest, sessions, list(csv.DictReader(roster)))
            replace_flat_exports(root, prepared, files)
    return run_id


def publish(root, cfg, model, users, sessions, context, diagnostics, extra_writer=None, *, conference_tables=None):
    scenario_id = cfg.get("scenario_id") or legacy_identity(cfg["org"], "queue" in cfg, "hierarchy" in cfg)
    check_destination(root, scenario_id)
    settings = conference_settings(cfg, model) if "conference" in cfg else None
    v2 = bool(settings and settings["enabled"])
    version = CONFERENCE_SCHEMA_VERSION if v2 else SCHEMA_VERSION
    if conference_tables is not None and not v2:
        raise ValueError("Conference tables require the v2 schema")
    profile = cfg if v2 or settings is None else {k: v for k, v in cfg.items() if k != "conference"}
    runs = root / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    with staging_directory(runs) as temporary, staging_directory(root) as prepared:
        stage = temporary / "dataset"
        stage.mkdir()
        for name, rows in (("users", users), ("sessions", sessions), ("session_context", context)):
            write_csv(stage / f"{name}.csv", rows)
        (stage / "sessions.json").write_text(json.dumps(sessions, indent=2) + "\n", encoding="utf-8")
        run_id = uuid.uuid4().hex
        if extra_writer:
            extra_writer(stage, run_id)
        if v2:
            if conference_tables is None:
                conference_tables = direct_sidecars(sessions, context, model)
            networks = settings["media"]["network_profiles"]
            traced = (stage / TRACE_EXPORT).is_file()
            conference_tables = validate_sidecars(conference_tables, sessions, users, networks, traced)
            for table in V2_TABLES:
                (stage / f"{table}.json").write_text(json.dumps(conference_tables[table], indent=2) + "\n",
                                                    encoding="utf-8")
        (stage / "validation.json").write_text(json.dumps(diagnostics, indent=2) + "\n", encoding="utf-8")
        files = {p.name: digest(p) for p in sorted(stage.iterdir())}
        manifest = {"run_id": run_id, "scenario_id": scenario_id, "generator_version": GENERATOR_VERSION,
                    "schema_version": version, "python_version": platform.python_version(), "seed": cfg["seed"],
                    "profile_sha256": config_hash(profile), "model_sha256": config_hash(model),
                    "peak_hours": cfg["peak_hours"], "timezone": cfg["timezone"], "files": files}
        if v2:
            manifest.update(V2_METADATA, effective_network_profiles=networks, trace_enabled=traced)
            manifest_files(manifest)
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        snapshot = runs / run_id
        for name in (*files, "manifest.json"):
            shutil.copyfile(stage / name, prepared / name)
        with publication_lock(root):
            current = root / "manifest.json"
            # A first publisher can stop after installing its snapshot but before
            # replacing the root manifest. That immutable run still owns the root.
            owners = (current,) if current.exists() else runs.glob("*/manifest.json")
            for owner in owners:
                current_manifest = json.loads(owner.read_text(encoding="utf-8"))
                if current_manifest.get("schema_version") != version:
                    raise ValueError(f"{root} belongs to schema {current_manifest.get('schema_version')!r}, got {version!r}")
                previous = published_identity(root, current_manifest)
                if previous != scenario_id:
                    raise ValueError(f"{root} belongs to scenario {previous!r}, got {scenario_id!r}")
            stage.rename(snapshot)
            # Commit a complete snapshot before touching compatibility files so
            # even an interrupted first publication has a repair source.
            (prepared / "manifest.json").replace(current)
            try:
                replace_flat_exports(root, prepared, files)
            except OSError as error:
                raise OSError(f"Run {run_id} committed. Repair flat exports with --repair-exports. {error}") from error
    return manifest
