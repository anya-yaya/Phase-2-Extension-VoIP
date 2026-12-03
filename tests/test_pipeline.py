import csv
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from itertools import combinations
from pathlib import Path
from unittest.mock import patch

from generate import FIELDS, MODEL_PATH, ROOT, load_json, verify_config
from voip.publication import digest, publish, repair_exports
from voip.validation import arrival_checks, enforce_criteria, graph_metrics, trace_checks, validate
from extension.dashboard import build_data
from voip.scheduler import LineCalendar, SupportQueue, generate
from voip.domain import RandomStreams, iso_utc
from voip.population import build_users
from voip.trace import TraceWriter


class PipelineTests(unittest.TestCase):
    def test_answered_duration_must_fit_window(self):
        cfg = load_json(ROOT / "config/enterprise.json")
        model = load_json(MODEL_PATH)
        cfg.update(days=1, categories={"business": 1}, outcomes={"answered": 1})
        rule = model["categories"]["business"]
        rule.update(hours=[9, 18], patterns={"routine": 1}, seconds=[86400, 86400])
        model["patterns"]["routine"] = 1
        with self.assertRaisesRegex(ValueError, "observation window"):
            verify_config(cfg, model)
        # A shorter history multiplier cannot help without a reachable parent.
        rule["seconds"] = [2_000_000, 2_000_001]
        with self.assertRaisesRegex(ValueError, "observation window"):
            verify_config(cfg, model)
        # From 09:00 there are 54,000 s left. A 20-ms codec rounds the
        # lower bound to 53,999.400 s, leaving exactly 600 ms for setup/ring.
        rule["seconds"] = [53999, 54000]
        cfg["duration_model"] = {"kind": "lognormal", "sigma": 0, "median_seconds": 53999.403}
        verify_config(cfg, model)
        cfg["duration_model"]["median_seconds"] = 53999.411
        with self.assertRaisesRegex(ValueError, "observation window"):
            verify_config(cfg, model)

    def test_ineligible_pattern_before_duration_bounds(self):
        for slug in ("enterprise", "customer-support"):
            cfg = load_json(ROOT / "config/extension" / f"{slug}.json")
            model = load_json(MODEL_PATH)
            rng = RandomStreams.from_seed(cfg["seed"])
            users = build_users(cfg, model, verify_config(cfg, model), rng.roster)
            rows, context = generate(cfg, model, users, rng.routing, None, rng)
            if slug == "enterprise":
                i = next(i for i,c in enumerate(context) if c["category"] == "business" and c["pattern"] == "routine"
                         and rows[i]["call_outcome"] == "answered")
                context[i]["pattern"] = "burst"
            else:
                i = next(i for i,c in enumerate(context) if c["queue_status"] and c["pattern"] == "routine")
                context[i]["pattern"] = "burst"
            with self.assertRaisesRegex(ValueError, "Ineligible .*pattern"):
                validate(cfg, model, users, rows, context)

    def test_reference_gaps_independent_of_broken_scheduler(self):
        cfg = load_json(ROOT / "config/extension/enterprise.json")
        model = load_json(MODEL_PATH)
        start = datetime(2026, 1, 5, 9, tzinfo=timezone.utc)
        offered = [start + timedelta(seconds=i) for i in range(600)]
        sessions = [{"start_time": iso_utc(t)} for t in offered]
        with patch("voip.scheduler.slots", return_value=offered):
            checks = arrival_checks(cfg, model, sessions, offered)
        for cohort in ("accepted", "offered"):
            self.assertEqual(checks[f"{cohort}_gap.mean"]["status"], "review")

    def test_rtp_timestamp_wrap_and_corruption(self):
        model = load_json(MODEL_PATH)
        cfg = {"seed": 7}
        row = dict(session_id="call", start_time="2026-01-05T09:00:00.000Z", codec="PCMU",
                   duration_ms=60, ring_duration_ms=0, media_duration_ms=60, packet_count=6)
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp)
            TraceWriter(cfg, model, [row], [{}])(stage, "run")
            path = stage / "media_trace.jsonl"
            events = [json.loads(line) for line in path.read_text().splitlines()]
            # PCMU increments 160 ticks per packet. Force both streams to wrap.
            for i,event in enumerate(events):
                if event["kind"] == "rtp":
                    event["timestamp"] = (2**32 - 160 + (i % 4) * 160) % 2**32
            def verify():
                path.write_text("".join(json.dumps(e) + "\n" for e in events))
                trace_checks(path, cfg, model, [row], [{}], "run")
            verify()
            for bad in (events[0]["timestamp"], 1, 2**32, -1, False):
                events[1]["timestamp"] = bad
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "RTP timestamp progression"):
                    verify()

    def test_duration_support_at_preflight(self):
        cfg = load_json(ROOT / "config/extension/customer-support.json")
        model = load_json(MODEL_PATH)
        cfg["duration_model"].update(sigma=0, median_seconds=500)
        with self.assertRaisesRegex(ValueError, "median outside category bounds"):
            verify_config(cfg, model)
        cfg["duration_model"]["sigma"] = .65
        verify_config(cfg, model)  # A nondegenerate law can reach the truncated interval.
        model["categories"]["support"]["seconds"] = [100, 100]
        with self.assertRaisesRegex(ValueError, "lognormal mass"):
            verify_config(cfg, model)

    def test_connected_duration_rejects_consistent_but_truncated_call(self):
        cfg = load_json(ROOT / "config/extension/enterprise.json")
        model = load_json(MODEL_PATH)
        rng = RandomStreams.from_seed(cfg["seed"])
        users = build_users(cfg, model, verify_config(cfg, model), rng.roster)
        rows, context = generate(cfg, model, users, rng.routing, None, rng)
        i = next(i for i, r in enumerate(rows) if r["call_outcome"] == "answered")
        row, detail = rows[i], context[i]
        interval = model["codec_packet_ms"][row["codec"]]
        removed = row["media_duration_ms"] - detail["early_media_duration_ms"] - interval
        row["duration_ms"] -= removed
        row["media_duration_ms"] -= removed
        row["packet_count"] -= 2 * (removed // interval)
        row["end_time"] = iso_utc(datetime.fromisoformat(row["end_time"]) - timedelta(milliseconds=removed))
        with self.assertRaisesRegex(ValueError, "Connected duration"):
            validate(cfg, model, users, rows, context)

    def test_all_profiles_meet_configured_targets_and_dashboard_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for extension in (False, True):
                for slug in ("enterprise", "customer-support"):
                    profile = ROOT / ("config/extension" if extension else "config") / f"{slug}.json"
                    dest = base / ("sample" if extension else "baseline") / slug
                    command = [sys.executable, "-B", str(ROOT / "generate.py"), "--output", str(dest),
                               "--config", str(profile)]
                    subprocess.run(command, check=True, capture_output=True)
                    report = load_json(dest / "validation.json")
                    checks = report["configured_vs_observed"]
                    self.assertEqual(report["sessions"], 600)
                    self.assertIn("distribution_diagnostics", report)
                    self.assertEqual(checks["accepted_gap.median"]["sample_size"], 599)
                    self.assertEqual(checks["offered_gap.median"]["sample_size"], 599)
                    self.assertEqual(checks["connected_ms.all.mean"]["status"], "pass")
                    self.assertEqual(report["media_quality"]["mos"], "unavailable (no quality model configured)")
                    self.assertTrue(all(v["status"] in {"pass", "insufficient_sample"} for v in checks.values()))
            with patch.object(build_data, "HERE", base / "dashboard"):
                self.assertIn("window.VOIP_DATA", build_data.bundle())
            cfg = load_json(profile)
            cfg["queue"]["service_target_share"] = 1
            strict_profile = base / "strict.json"
            strict_profile.write_text(json.dumps(cfg))
            manifest = (dest / "manifest.json").read_bytes()
            failed = subprocess.run(command[:-1] + [str(strict_profile)], capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("queue.service_level", failed.stderr)
            self.assertEqual((dest / "manifest.json").read_bytes(), manifest)

    def test_in_range_duration_distribution_drift_fails(self):
        cfg = load_json(ROOT / "config/enterprise.json")
        model = load_json(MODEL_PATH)
        rng = RandomStreams.from_seed(cfg["seed"])
        users = build_users(cfg, model, verify_config(cfg, model), rng.roster)
        with patch("voip.session.duration_seconds", side_effect=lambda cfg, cat, rng: cat["seconds"][0]):
            rows, context = generate(cfg, model, users, rng.routing, None, rng)
        with self.assertRaisesRegex(ValueError, "connected_ms.all.mean"):
            validate(cfg, model, users, rows, context)

    def test_effective_media_preflight(self):
        cfg = load_json(ROOT / "config/enterprise.json")
        model = load_json(MODEL_PATH)
        model["categories"]["business"]["codecs"] = dict.fromkeys(cfg["codecs"], 0)
        with self.assertRaisesRegex(ValueError, "answered-call media for business"):
            verify_config(cfg, model)
        model["codec_packet_ms"]["PCMU"] = 0
        with self.assertRaisesRegex(ValueError, "packet interval"):
            verify_config(cfg, model)

    def test_profile_and_model_preflight(self):
        cfg = load_json(ROOT / "config/extension/enterprise.json")
        model = load_json(MODEL_PATH)
        cases = [
            ({k: v for k, v in cfg.items() if k != "org"}, "org"),
            (dict(cfg, frequent_contacts=1.5), "frequent_contacts"),
            (dict(cfg, duration_model={"kind": "lomax", "scale_seconds": 60, "shape": 0}),
             "duration_model.shape"),
            (dict(cfg, duration_model={"kind": "lognormal", "median_seconds": -1, "sigma": 1}),
             "duration_model.median_seconds"),
        ]
        for profile, field in cases:
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                verify_config(profile, model)
        model["categories"]["business"]["seconds"] = [20, 1]
        with self.assertRaisesRegex(ValueError, "business.seconds"):
            verify_config(cfg, model)

    def test_hour_keys_are_normalized_or_rejected_as_duplicates(self):
        cfg = load_json(ROOT / "config/extension/customer-support.json")
        model = load_json(MODEL_PATH)
        expected = cfg["hour_weights"].copy()
        staffing = cfg["queue"]["staffing"].copy()
        cfg["hour_weights"] = {hour.zfill(2): value for hour, value in expected.items()}
        cfg["queue"]["staffing"] = {hour.zfill(2): count for hour, count in staffing.items()}
        verify_config(cfg, model)
        self.assertEqual(cfg["hour_weights"], expected)
        self.assertEqual(cfg["queue"]["staffing"], staffing)
        for field, values in (("hour_weights", cfg["hour_weights"]), ("queue.staffing", cfg["queue"]["staffing"])):
            with self.subTest(field=field):
                values["08"] = values["8"]
                with self.assertRaisesRegex(ValueError, f"Duplicate hour.*{field}"):
                    verify_config(cfg, model)
                del values["08"]

    def test_graph_pair_counts_match_enumeration(self):
        # Two disconnected triangles and one isolate. Label propagation
        # identifies one inferred community per component in this graph.
        inferred = dict(zip("abcdefg", ("first",) * 3 + ("second",) * 3 + ("isolated",)))
        pairs = list(combinations(inferred, 2))
        edges = [(a, b) for a, b in pairs if inferred[a] == inferred[b]]
        sessions = [{"caller_id": a, "callee_id": b} for a, b in edges]
        for communities in ("xxxyyzz", "xyxyxyz", "xxxxxxx", "abcdefg"):
            with self.subTest(communities=communities):
                groups = dict(zip(inferred, communities))
                users = {uid: {"community": group, "user_type": "internal", "frequent_contacts": []}
                         for uid, group in groups.items()}
                metrics = graph_metrics(users, sessions)
                agreement = sum((groups[a] == groups[b]) == (inferred[a] == inferred[b]) for a, b in pairs)
                self.assertEqual(metrics["community_pair_agreement"], agreement / len(pairs))
                self.assertEqual(metrics["component_sizes"], [3, 3, 1])
                for field, within in (("intra_community_edge_density", True),
                                      ("inter_community_edge_density", False)):
                    possible = sum((groups[a] == groups[b]) == within for a, b in pairs)
                    observed = sum((groups[a] == groups[b]) == within for a, b in edges)
                    self.assertEqual(metrics[field], observed / possible if possible else None)

    def test_independent_validation_detects_corrupt_exports(self):
        cfg = load_json(ROOT / "config/extension/customer-support.json")
        model = load_json(MODEL_PATH)
        rng = RandomStreams.from_seed(cfg["seed"])
        users = build_users(cfg, model, verify_config(cfg, model), rng.roster)
        sessions, context = generate(cfg, model, users, rng.routing, None, rng)
        validate(cfg, model, users, sessions, context)
        for count in (0, len(sessions) - 1):
            with self.assertRaisesRegex(ValueError, "Expected 600"):
                validate(cfg, model, users, sessions[:count], context[:count])
        target = next(i for i, c in enumerate(context) if c["queue_status"] == "abandoned")
        for change, error in (({"relationship": "random"}, "queue context"),
                              ({"queue_status": None}, "queue context"),
                              ({"reporting_relation": "typo"}, "reporting_relation")):
            changed = context.copy()
            changed[target] = dict(context[target], **change)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, error):
                validate(cfg, model, users, sessions, changed)

    def test_publication_and_dashboard_enforce_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            samples = base / "sample"
            command = [sys.executable, "-B", str(ROOT / "generate.py")]
            for slug in ("enterprise", "customer-support"):
                cfg = load_json(ROOT / "config/extension" / f"{slug}.json")
                cfg.pop("avg_daily_outgoing")
                cfg["sessions"] = 2
                profile = base / f"{slug}.json"
                profile.write_text(json.dumps(cfg))
                subprocess.run(command + ["--config", str(profile), "--output", str(samples / slug)],
                               check=True, capture_output=True)
            enterprise = samples / "enterprise"
            before = (enterprise / "manifest.json").read_bytes()
            manifest = json.loads(before)
            self.assertEqual(manifest["scenario_id"], "enterprise")
            failed = subprocess.run(command + ["--config", str(base / "customer-support.json"),
                                              "--output", str(enterprise)], capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("belongs to scenario", failed.stderr)
            self.assertEqual((enterprise / "manifest.json").read_bytes(), before)
            self.assertEqual(len(list((enterprise / "runs").iterdir())), 1)
            from voip.publication import check_destination
            with patch("voip.publication.SAMPLE_ROOT", samples):
                with self.assertRaisesRegex(ValueError, "requires scenario_id"):
                    check_destination(enterprise, "customer-support")
            with patch.object(build_data, "HERE", base / "dashboard"):
                self.assertIn("window.VOIP_DATA", build_data.bundle())
                snapshot = enterprise / "runs" / manifest["run_id"]
                original_manifest = manifest.copy()
                original_manifest["files"] = manifest["files"].copy()
                cases = [
                    ("users.csv", lambda s: s.replace("community,", "", 1), "missing columns: community"),
                    ("session_context.csv", lambda s: s + s.splitlines(keepends=True)[1], "duplicate session_id"),
                    ("session_context.csv", lambda s: "".join(s.splitlines(keepends=True)[:-1]), "no row for session"),
                    ("sessions.json", lambda s: s.replace('"caller_id": "USR-', '"caller_id": "MISSING-', 1),
                     "unknown caller_id"),
                ]
                for filename, change, message in cases:
                    with self.subTest(filename=filename, message=message):
                        path = snapshot / filename
                        original = path.read_bytes()
                        path.write_text(change(path.read_text(encoding="utf-8")), encoding="utf-8")
                        manifest["files"][filename] = digest(path)
                        for folder in (enterprise, snapshot):
                            (folder / "manifest.json").write_text(json.dumps(manifest))
                        with self.assertRaisesRegex(ValueError, f"enterprise.*{filename}.*{message}"):
                            build_data.bundle()
                        path.write_bytes(original)
                        manifest["files"][filename] = original_manifest["files"][filename]
                # A pre-identity snapshot can still be verified from its own diagnostics.
                manifest.pop("scenario_id")
                for folder in (enterprise, enterprise / "runs" / manifest["run_id"]):
                    (folder / "manifest.json").write_text(json.dumps(manifest))
                self.assertIn("window.VOIP_DATA", build_data.bundle())
                enterprise.rename(base / "saved-enterprise")
                (samples / "customer-support").rename(enterprise)
                with self.assertRaisesRegex(ValueError, "contains scenario"):
                    build_data.bundle()

    def test_simultaneous_line_reservations(self):
        stamp = datetime.now(timezone.utc)
        calendar = LineCalendar(2)
        for seconds in (3, 5):
            calendar.reserve("a", stamp, stamp + timedelta(seconds=seconds))
        with self.assertRaisesRegex(ValueError, "capacity"):
            calendar.reserve("a", stamp, stamp + timedelta(seconds=10))
        self.assertEqual(calendar.ready("a", stamp), stamp + timedelta(seconds=3))

    def test_calls_before_future_queue_reservation(self):
        start = datetime(2026, 1, 5, 15, 58, tzinfo=timezone.utc)
        service = start + timedelta(minutes=2)
        end = service + timedelta(minutes=5)
        calendar = LineCalendar(1)
        calendar.reserve("agent", service, end)
        self.assertEqual(calendar.ready("agent", start), start)
        with self.assertRaisesRegex(ValueError, "capacity"):
            calendar.reserve("agent", start, service + timedelta(milliseconds=1))
        calendar.reserve("agent", start, service)
        self.assertEqual(calendar.ready("agent", start), end)

    def test_multiline_capacity_checks_actual_overlap(self):
        start = datetime.now(timezone.utc)
        boundary = start + timedelta(seconds=1)
        end = boundary + timedelta(seconds=1)
        calendar = LineCalendar(2)
        calendar.reserve("agent", start, boundary)
        calendar.reserve("agent", boundary, end)
        calendar.reserve("agent", start, end)
        with self.assertRaisesRegex(ValueError, "capacity"):
            calendar.reserve("agent", boundary, end)

    def test_replenishment_and_saturation(self):
        cfg = load_json(ROOT / "config/enterprise.json")
        cfg.update(sessions=2, categories={"business": 1}, outcomes={"answered": 1},
                   active_fraction=1, population={"employee": 2}, relationships={"random": 1})
        model = load_json(MODEL_PATH)
        streams = RandomStreams.from_seed(1)
        users = build_users(cfg, model, verify_config(cfg, model), streams.roster)
        for user in users.values():
            user.update(active_days="both", active_hours_local=[9, 18])
        stamp = datetime(2026, 1, 5, 11, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        primary = [(stamp, False), (stamp, False)]
        with patch("voip.scheduler.candidate_slots", return_value=primary):
            with self.assertRaisesRegex(ValueError, "Rejected arrivals"):
                generate(cfg, model, users, streams.routing, None, streams)
        spare = (stamp + timedelta(hours=1), True)
        offered = []
        with patch("voip.scheduler.candidate_slots", return_value=primary + [spare]):
            rows, _ = generate(cfg, model, users, streams.routing, None, streams, offered_starts=offered)
        self.assertEqual(offered, [stamp, stamp])
        self.assertEqual(len(rows), 2)
        self.assertEqual(datetime.fromisoformat(rows[1]["start_time"]), spare[0])

    def test_staff_change_during_wait(self):
        import random
        rng = random.Random(42)
        stamp = datetime(2026, 1, 5, 15, 59, 59, tzinfo=timezone.utc)
        rules = {"staffing": {"15": 1, "16": 1}, "redial_window_minutes": 1,
                 "redial_probability": 0, "patience_median_seconds": 15, "patience_sigma": 0}
        users = {uid: dict(user_id=uid, role="support_agent", active_in_observation=True,
                           active_days="both", active_hours_local=hours)
                 for uid, hours in (("a", [8, 16]), ("b", [16, 22]))}
        queue = SupportQueue({"queue": rules}, users, rng)
        calendar = LineCalendar(1)
        calendar.reserve("a", stamp, stamp + timedelta(seconds=10))
        _, agent, service, _ = queue.route(stamp, [{"user_id": "customer"}], calendar)
        self.assertEqual((agent["user_id"], service["wait_ms"]), ("b", 1000))

    def test_network_and_receiver_metrics(self):
        key = dict(session_id="s", phase="connected", direction="caller_to_callee")
        def events(network):
            writer = TraceWriter({"seed": 1, "trace_network": network}, {}, [], [])
            return list(writer.stream(key, 0, 400, 20, 48000, 111))
        clean = events({})
        self.assertEqual(len(clean), 21)
        self.assertEqual((clean[1]["timestamp"] - clean[0]["timestamp"]) % 2**32, 960)
        self.assertEqual(clean[-1]["received"], 20)
        self.assertEqual(clean[-1]["rtcp_jitter_ticks"], 0)
        self.assertEqual(clean[-1]["rtcp_fraction_lost"], 0)
        lost = events({"burst_start_probability": 1, "burst_end_probability": 0})
        self.assertEqual(lost[-1]["network_lost"], 20)
        impaired = events({"delay_ms": 100, "jitter_ms": 100, "playout_delay_ms": 10})
        self.assertGreater(impaired[-1]["reordered"], 0)
        self.assertGreater(impaired[-1]["rtcp_jitter_ticks"], 0)
        self.assertGreater(impaired[-1]["late_discarded"], 0)
        self.assertEqual(impaired[-1]["received"], 20)
        self.assertEqual(impaired[-1]["rtcp_cumulative_lost"], 0)
        for value in (1e308, 10**400):
            with self.assertRaisesRegex(ValueError, "trace_network.delay_ms"):
                events({"delay_ms": value})
        writer = TraceWriter({"seed": 1, "trace_network": {"delay_ms": 3_600_000}}, {}, [], [])
        with self.assertRaisesRegex(ValueError, "RTP tick range"):
            list(writer.stream(key, 0, 400, 20, 2**32 - 1, 111))

    def test_flat_export_recovery_after_interrupted_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = load_json(ROOT / "config/enterprise.json")
            model = load_json(MODEL_PATH)
            rows = [{"value": "published"}]

            def fail_mid_refresh(destination, prepared, files):
                name = next(iter(files))
                (prepared / name).replace(destination / name)
                raise PermissionError("injected failure")

            with patch("voip.publication.replace_flat_exports", side_effect=fail_mid_refresh):
                with self.assertRaisesRegex(OSError, "committed.*--repair-exports"):
                    publish(root, cfg, model, rows, rows, rows, {})
            manifest = load_json(root / "manifest.json")
            snapshot = root / "runs" / manifest["run_id"]
            self.assertTrue((snapshot / "manifest.json").exists())
            self.assertFalse((root / "users.csv").exists())
            (root / "media_trace.jsonl").write_text("stale trace")
            self.assertEqual(repair_exports(root), manifest["run_id"])
            self.assertEqual(repair_exports(root), manifest["run_id"])
            self.assertFalse((root / "media_trace.jsonl").exists())
            for name, checksum in manifest["files"].items():
                self.assertEqual(digest(root / name), checksum)
            (snapshot / "sessions.csv").write_text("corrupted snapshot")
            with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
                repair_exports(root)
            self.assertEqual(digest(root / "sessions.csv"), manifest["files"]["sessions.csv"])

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_publication_respects_shared_umask(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = load_json(ROOT / "config/enterprise.json")
            model = load_json(MODEL_PATH)
            rows = [{"value": "published"}]
            original_umask = os.umask(0o027)
            try:
                manifest = publish(root, cfg, model, rows, rows, rows, {})
            finally:
                os.umask(original_umask)
            snapshot = root / "runs" / manifest["run_id"]
            self.assertEqual(stat.S_IMODE(snapshot.stat().st_mode), 0o750)
            for path in (root / "manifest.json", snapshot / "users.csv", root / "users.csv"):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)

    def test_cli_snapshot_and_trace_reconciliation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = load_json(ROOT / "config/enterprise.json")
            cfg.update(sessions=16, outcomes={"answered": 1},
                       trace_network={"jitter_ms": 12, "burst_start_probability": .1,
                                      "burst_end_probability": .4})
            profile = root / "scenario.json"
            profile.write_text(json.dumps(cfg))
            model = load_json(MODEL_PATH)
            for category in model["categories"].values():
                category["seconds"] = [1, 1]
            model_path = root / "model.json"
            model_path.write_text(json.dumps(model))
            out = root / "out"
            cmd = [sys.executable, "-B", str(ROOT / "generate.py"), "--config", str(profile),
                   "--model", str(model_path), "--output", str(out)]
            subprocess.run(cmd + ["--media-trace"], check=True, capture_output=True)
            manifest = load_json(out / "manifest.json")
            snapshot = out / "runs" / manifest["run_id"]
            for name, checksum in manifest["files"].items():
                self.assertEqual(checksum, digest(snapshot / name))
                self.assertEqual(checksum, digest(out / name))
            rows = load_json(out / "sessions.json")
            with (out / "sessions.csv").open(newline="") as stream:
                self.assertEqual(next(csv.reader(stream)), FIELDS)
            events = [json.loads(line) for line in (snapshot / "media_trace.jsonl").read_text().splitlines()]
            checks = load_json(snapshot / "validation.json")["configured_vs_observed"]
            summaries = [e for e in events if e["kind"] == "receiver_summary"]
            loss = sum(e["network_lost"] for e in summaries) / sum(e["sent"] for e in summaries)
            jitter = [e["rtcp_jitter_ticks"] * 1000 / e["clock_hz"] for e in summaries if e["received"]]
            self.assertEqual(checks["trace.packet_loss"]["observed"], loss)
            self.assertAlmostEqual(checks["trace.receiver_jitter"]["observed"], sum(jitter) / len(jitter))
            for metric in ("trace.packet_loss", "trace.receiver_jitter"):
                self.assertEqual(checks[metric]["status"], "pass")
                self.assertGreater(checks[metric]["observed"], 0)
            clean = dict(cfg, trace_network={})
            wrong = trace_checks(snapshot / "media_trace.jsonl", clean, model, rows, [{} for _ in rows],
                                 manifest["run_id"])
            for metric in wrong:
                with self.assertRaisesRegex(ValueError, metric):
                    enforce_criteria({metric: wrong[metric]})
            for row in rows:
                packets = [e for e in events if e["session_id"] == row["session_id"] and e["kind"] == "rtp"]
                self.assertEqual(len(packets), row["packet_count"])
                self.assertTrue(all(e["run_id"] == manifest["run_id"] for e in packets))
            subprocess.run(cmd, check=True, capture_output=True)
            self.assertEqual(rows, load_json(out / "sessions.json"))
            self.assertFalse((out / "media_trace.jsonl").exists())
            self.assertTrue((snapshot / "media_trace.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
