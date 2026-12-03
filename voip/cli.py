from collections import Counter, defaultdict
from pathlib import Path
from .publication import publish, repair_exports
from .trace import TraceWriter
import argparse
from .domain import RandomStreams
from .config import MODEL_PATH, ROOT, RunInputs
from .population import build_users
from .scheduler import generate
from .validation import enforce_criteria, report, trace_checks, validate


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
    if conference_enabled and args.media_trace:
        parser.error("--media-trace currently requires a phase1-18/v1 profile")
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

        publish(args.output, cfg, model, list(users.values()), sessions, context, diagnostics,
                write_validated_trace if args.media_trace else None)
    except (OSError, ValueError) as error:
        parser.error(f"{args.output}: {error}")
    print(f"{cfg['org']}: validated {len(users)} users and {len(sessions)} sessions")
    if conference_enabled:
        print("Published phase2-conference/v2 with two-party sessions and zero conference decisions.")
