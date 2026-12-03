from collections import Counter, defaultdict
from pathlib import Path
from .publication import publish, repair_exports
from .trace import TraceWriter
import argparse
from .domain import RandomStreams
from .config import MODEL_PATH, ROOT, RunInputs
from .population import build_users
from .scheduler import generate
from .validation import report, validate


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
    streams = RandomStreams.from_seed(cfg["seed"])
    audit = {key: defaultdict(Counter) for key in ("expected", "variance", "observed")}
    users = build_users(cfg, model, inputs.networks, streams.roster, audit)
    sessions, context = generate(cfg, model, users, streams.routing, audit, streams)
    validate(cfg, model, users, sessions, context)
    diagnostics = report(cfg, users, sessions, context, audit)
    try:
        traces = TraceWriter(cfg, model, sessions, context) if args.media_trace else None
        publish(args.output, cfg, model, list(users.values()), sessions, context, diagnostics, traces)
    except (OSError, ValueError) as error:
        parser.error(f"{args.output}: {error}")
    print(f"{cfg['org']}: validated {len(users)} users and {len(sessions)} sessions")
