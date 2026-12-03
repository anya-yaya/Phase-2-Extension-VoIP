"""Publish a verified immutable run and refresh the legacy flat export paths."""

import csv
import hashlib
import json
import os
import platform
import shutil
import uuid
from contextlib import contextmanager

from .config import ROOT

SAMPLE_ROOT = ROOT / "extension" / "sample"
DASHBOARD_IDS = ("enterprise", "customer-support")

GENERATOR_VERSION = "2.1"
SCHEMA_VERSION = "phase1-18/v1"
FLAT_EXPORTS = {"users.csv", "sessions.csv", "sessions.json", "session_context.csv", "validation.json"}
TRACE_EXPORT = "media_trace.jsonl"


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
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        run_id = uuid.UUID(hex=manifest["run_id"]).hex
        snapshot = root / "runs" / run_id
        files = manifest["files"]
        if (not isinstance(files, dict)
                or not FLAT_EXPORTS <= files.keys() <= FLAT_EXPORTS | {TRACE_EXPORT}
                or json.loads((snapshot / "manifest.json").read_text(encoding="utf-8")) != manifest):
            raise ValueError(f"Invalid snapshot manifest for {run_id}")
        with staging_directory(root) as prepared:
            for name, checksum in files.items():
                target = prepared / name
                shutil.copyfile(snapshot / name, target)
                if digest(target) != checksum:
                    raise ValueError(f"Checksum mismatch for {run_id}/{name}")
            replace_flat_exports(root, prepared, files)
    return run_id


def publish(root, cfg, model, users, sessions, context, diagnostics, extra_writer=None):
    scenario_id = cfg.get("scenario_id") or legacy_identity(cfg["org"], "queue" in cfg, "hierarchy" in cfg)
    check_destination(root, scenario_id)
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
        (stage / "validation.json").write_text(json.dumps(diagnostics, indent=2) + "\n", encoding="utf-8")
        files = {p.name: digest(p) for p in sorted(stage.iterdir())}
        manifest = {"run_id": run_id, "scenario_id": scenario_id, "generator_version": GENERATOR_VERSION,
                    "schema_version": SCHEMA_VERSION, "python_version": platform.python_version(), "seed": cfg["seed"],
                    "profile_sha256": config_hash(cfg), "model_sha256": config_hash(model),
                    "peak_hours": cfg["peak_hours"], "timezone": cfg["timezone"], "files": files}
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        snapshot = runs / run_id
        for name in (*files, "manifest.json"):
            shutil.copyfile(stage / name, prepared / name)
        with publication_lock(root):
            current = root / "manifest.json"
            if current.exists():
                previous = published_identity(root, json.loads(current.read_text(encoding="utf-8")))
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
