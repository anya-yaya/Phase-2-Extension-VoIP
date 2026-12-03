from collections import Counter, defaultdict
from pathlib import Path
from .publication import publish, repair_exports
from .trace import TraceWriter, write_conference_trace
import argparse
from .domain import RandomStreams
from .config import MODEL_PATH, ROOT, RunInputs, conference_settings
from .population import build_users
from .scheduler import generate, schedule_conferences
from .validation import (conference_checks, conference_trace_checks, enforce_criteria, queue_ledger,
                         report, trace_checks, validate)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "enterprise.json")
    parser.add_argument("--model", type=Path, default=MODEL_PATH)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--media-trace", action="store_true", help="write directional RTP events and receiver statistics")
    parser.add_argument("--repair-exports", action="store_true", help="restore flat exports from the current snapshot")
    args = parser.parse_args()
    if args.repair_exports:
        if args.media_trace:
            parser.error("--repair-exports and --media-trace cannot be combined")
        try:
            run_id = repair_exports(args.output)
        except (OSError, ValueError, KeyError) as error:
            parser.error(f"{args.output}: {error}")
        print(f"Restored flat exports from run {run_id}")
        return
    try:
        inputs = RunInputs.load(args.config, args.model)
    except (ValueError, OSError) as error:
        parser.error(f"profile {args.config}, model {args.model}: {error}")
    cfg, model = inputs.scenario, inputs.model
    conference_enabled = cfg.get("conference", {}).get("enabled", False)
    streams = RandomStreams.from_seed(cfg["seed"])
    audit = {key: defaultdict(Counter) for key in ("expected", "variance", "observed")}
    users = build_users(cfg, model, inputs.networks, streams.roster, audit)
    offered_starts = []
    sessions, context = generate(cfg, model, users, streams.routing, audit, streams, offered_starts=offered_starts)
    try:
        metrics = {}
        validate(cfg, model, users, sessions, context, offered_starts=offered_starts, configured_metrics=metrics)
        diagnostics = report(cfg, users, sessions, context, audit)
        diagnostics["configured_vs_observed"] = metrics
        diagnostics["media_quality"] = {
            "trace": "enabled" if args.media_trace else "disabled",
            "mos": "unavailable (no quality model configured)",
        }

        def write_validated_trace(stage, run_id):
            TraceWriter(cfg, model, sessions, context)(stage, run_id)
            qos = trace_checks(stage / "media_trace.jsonl", cfg, model, sessions, context, run_id)
            enforce_criteria(qos)
            metrics.update(qos)

        writer = write_validated_trace if args.media_trace else None
        tables = None
        if conference_enabled:
            settings = conference_settings(cfg, model)
            primary = queue_ledger(sessions, context, offered_starts)
            tables = schedule_conferences(cfg, model, settings, users, sessions, context)

            def finalize_conference(stage, run_id):
                if args.media_trace:
                    write_conference_trace(stage, run_id, cfg, model, settings, tables)
                metrics.update(conference_checks(cfg, model, settings, users, sessions, context,
                                                 offered_starts, primary, tables, traced=args.media_trace))
                if args.media_trace:
                    metrics.update(conference_trace_checks(stage / "media_trace.jsonl", cfg, settings, tables, run_id))
            writer = finalize_conference
        publish(args.output, cfg, model, list(users.values()), sessions, context, diagnostics,
                writer, conference_tables=tables)
    except (OSError, ValueError) as error:
        parser.error(f"{args.output}: {error}")
    print(f"{cfg['org']}: validated {len(users)} users and {len(sessions)} sessions")
    if conference_enabled:
        count = sum(s["conference_id"] is not None for s in tables["sessions_v2"])
        print(f"Published phase2-conference/v2 with {count} admitted conferences.")
