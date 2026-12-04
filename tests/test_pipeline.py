import csv
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from datetime import datetime, timedelta, timezone
from itertools import combinations
from pathlib import Path
from unittest.mock import patch

from generate import FIELDS, MODEL_PATH, ROOT, load_json, verify_config
from voip.config import conference_settings
from voip.publication import CONFERENCE_SCHEMA_VERSION, SCHEMA_VERSION, digest, publish, repair_exports
from voip.validation import arrival_checks, enforce_criteria, graph_metrics, trace_checks, validate
from extension.dashboard import build_data
from voip.scheduler import LineCalendar, SupportQueue, generate
from voip.domain import V2_TABLES, RandomStreams, iso_utc
from voip.population import build_users
from voip.trace import DEFAULT_NETWORK, TraceWriter
from voip import cli
from voip.scheduler import primary_calendar, schedule_conferences
from voip.trace import write_conference_trace
from voip.validation import conference_checks, conference_trace_checks, queue_ledger, supervisor_delay_reference


# SHA-256 of the frozen writer's sorted filename-to-checksum map (Windows, POSIX).
V1_HASHES = {
    (False, "enterprise"): ("6c546a10a55218a1bd88b592a2a0feab9f3feca1b7e76f41f26f4f833d68fd85",
                            "c73fed04aeb1c9063ade5e7d84280e21bbb9abf00b45400f8e5393197b03edff"),
    (False, "customer-support"): ("aacb44a044ecf631414cb63011802044382c00f39c4d40e7680550fc77bb8ad2",
                                  "8b78e5d037e9bafb6372334cd713ed86798f0aa68b040eabe6c0d564b47b393f"),
    (True, "enterprise"): ("4e67068b017aa50658b0f57e2124d5de1ac19e680fa966825935de5935faf122",
                           "9cda6fde84e57ca723d0e9eef8a6446410667838ac5769888dd52c780efbdc12"),
    (True, "customer-support"): ("f6847c3d46e8240ca22963b537ee5b1ce04bbf0424b74b0685c4af98bc109dce",
                                 "77797f0c3c587e1f612406ab8a1e67560daf4d46b7d2f7a9102d814474182066"),
}
V1_PROFILE_HASHES = {
    (False, "enterprise"): "2dadcc5a931c5644cbf4448e20941cec7b57540286933088890ee89b93194028",
    (False, "customer-support"): "bc07828b189dbf71a8835b94864af5e22bd20e508fd4cc20eaf98cae2c722e23",
    (True, "enterprise"): "b89260aac5c50a572159e396880bc36552731f0993574037ef30b6c0f868f46a",
    (True, "customer-support"): "9567265b673d620ac102d5afe8440d044a44a2dba84d9c14a2fe38353e7b861c",
}


def conference_fixture():
    # Independent wire-format example: the third attendee leaves for one second and rejoins.
    start, answer, leave, rejoin, end = [f"2026-01-05T09:00:0{i}.000Z" for i in range(5)]
    users = [dict(user_id=u, role="employee", user_type="internal", department="sales", community="A")
             for u in ("a", "b", "c")]
    attempt = dict(session_id="s1", caller_id="a", callee_id="b", caller_ip="192.0.2.1", callee_ip="192.0.2.2",
                   start_time=start, end_time=end, duration_ms=4000, media_duration_ms=3000, ring_duration_ms=1000,
                   signaling_protocol="SIP", signaling_available=True, media_protocol="RTP", codec="PCMU",
                   call_outcome="answered", media_encryption_status="unencrypted", packet_count=300, wav_file_ref=None)
    context = [dict(session_id="s1", category="business", reporting_relation="same_department", queue_status="")]
    session = dict(session_id="s1", session_kind="enterprise_meeting", conference_id="conf1", caller_id="a",
                   callee_id="b", start_time=start, end_time=end, duration_ms=4000, ring_duration_ms=1000,
                   call_outcome="answered", signaling_protocol="SIP", signaling_available=True, answer_time=answer,
                   connected_duration_ms=3000, early_media_duration_ms=0, mcu_start_time=answer,
                   human_participant_count=3, peak_concurrent_humans=3, sent_packet_count=800)
    people, streams = [], []
    for uid, role in (("a", "host"), ("b", "invitee"), ("c", "invitee"), (None, "bridge")):
        pid = uid or "mcu"
        spans = [(answer, leave), (rejoin, end)] if uid == "c" else [(answer, end)]
        attendance = [dict(interval_index=i, joined_at=l, left_at=r) for i, (l, r) in enumerate(spans)]
        people.append(dict(participant_id=pid, session_id="s1", endpoint_kind="human" if uid else "MCU_BRIDGE",
                           user_id=uid, session_role=role, can_send=True, can_receive=True,
                           attendance_intervals=attendance, talk_spurts=[]))
        if uid is None:
            continue
        for i, (left, right) in enumerate(spans):
            for sender, receiver in ((pid, "mcu"), ("mcu", pid)):
                uplink = sender == pid
                streams.append(dict(stream_id=f"stream{len(streams)}", session_id="s1",
                    sender_participant_id=sender, receiver_participant_id=receiver,
                    sender_interval_index=i if uplink else 0, receiver_interval_index=0 if uplink else i,
                    phase="connected", path_kind="mcu_uplink" if uplink else "mcu_downlink",
                    start_time=left, end_time=right, codec="PCMU", media_protocol="RTP", network_profile_id="default",
                    ptime_ms=20, clock_hz=8000, payload_type=0, ssrc=100 + len(streams),
                    sent_packet_count=50 if uid == "c" else 150, received_packet_count=None,
                    network_lost_packet_count=None, late_discard_count=None, reordered_packet_count=None,
                    receiver_jitter_ticks=None, receiver_jitter_ms=None, estimated_mos=None, mos_model_id=None))
    tables = dict(sessions_v2=[session], participants=people, media_streams=streams,
                  conference_decisions=[dict(session_id="s1", conference_id="conf1", decision="admitted")])
    return users, [attempt], context, tables


class PipelineTests(unittest.TestCase):
    def test_packaged_v1_samples_build_without_history_and_detect_flat_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for slug in ("enterprise", "customer-support"):
                source = ROOT / "extension/sample" / slug
                dest = base / "sample" / slug
                dest.mkdir(parents=True)
                manifest = load_json(source / "manifest.json")
                for name in (*manifest["files"], "manifest.json"):
                    shutil.copyfile(source / name, dest / name)
            expected = build_data.bundle()
            with patch.object(build_data, "HERE", base / "dashboard"):
                self.assertEqual(build_data.bundle(), expected)
                (dest / "validation.json").write_text("{}")
                with self.assertRaisesRegex(ValueError, "Checksum mismatch for validation.json"):
                    build_data.bundle()

    def test_v1_trace_rejects_phase_identity_sequence_payload_and_delay_faults(self):
        cfg = {"seed": 7}
        model = load_json(MODEL_PATH)
        row = dict(session_id="call", start_time="2026-01-05T09:00:00.000Z", codec="PCMU",
                   duration_ms=160, ring_duration_ms=80, media_duration_ms=100, packet_count=8)
        context = [dict(early_media_packet_count=2, early_media_duration_ms=40)]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            TraceWriter(cfg, model, [row], context)(folder, "run")
            path = folder / "media_trace.jsonl"
            original = [json.loads(line) for line in path.read_text().splitlines()]
            def verify(events):
                path.write_text("".join(json.dumps(e) + "\n" for e in events))
                trace_checks(path, cfg, model, [row], context, "run")
            wrapped = deepcopy(original)
            for i, e in enumerate(wrapped[:3]):
                if i < 2:
                    e["sequence"] = (65535 + i) % 65536
                else:
                    e["rtcp_extended_highest_sequence"] = 65536
            verify(wrapped)
            for index, key, value, error in (
                    (0, "send_ms", original[0]["send_ms"]+1, "send interval"),
                    (3, "send_ms", original[3]["send_ms"]+1, "send interval"),
                    (1, "sequence", original[0]["sequence"], "sequence"),
                    (0, "ssrc", 0, "SSRC"), (2, "ssrc", 0, "SSRC"),
                    (0, "payload_type", 111, "RTP event"),
                    (0, "arrival_ms", original[0]["send_ms"]+45, "Transit delay")):
                with self.subTest(field=key, index=index), self.assertRaisesRegex(ValueError, error):
                    changed = deepcopy(original)
                    changed[index][key] = value
                    verify(changed)

    def test_conference_downlinks_label_scheduled_speech_and_enforce_transit(self):
        tables = conference_fixture()[-1]
        settings = {"media": {"network_profiles": {"default": DEFAULT_NETWORK,
            "drop": dict(DEFAULT_NETWORK, burst_start_probability=1, burst_end_probability=0)}}}
        for leg in tables["media_streams"]:
            if leg["path_kind"] == "mcu_uplink":
                leg["network_profile_id"] = "drop"
        for p in tables["participants"]:
            if p["user_id"]:
                p["talk_spurts"] = [dict(interval_index=i["interval_index"], start_time=i["joined_at"],
                                         end_time=i["left_at"]) for i in p["attendance_intervals"]]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            cfg = {"seed": 7}
            write_conference_trace(folder, "run", cfg, load_json(MODEL_PATH), settings, tables)
            path = folder / "media_trace.jsonl"
            conference_trace_checks(path, cfg, settings, tables, "run")
            events = [json.loads(line) for line in path.read_text().splitlines()]
            delivered = [e for e in events if e["kind"] == "rtp" and not e["lost"]]
            self.assertTrue(delivered)
            self.assertTrue(all(e["talker_participant_ids"] and e["talker_basis"] == "scheduled_source_activity"
                                for e in delivered))
            for e in delivered:
                e["arrival_ms"] += 20
            path.write_text("".join(json.dumps(e) + "\n" for e in events))
            with self.assertRaisesRegex(ValueError, "Transit delay"):
                conference_trace_checks(path, cfg, settings, tables, "run")

    def test_dashboard_rejects_checksummed_impossible_receiver_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmd, root = self.conference_cli_inputs(Path(tmp))
            with patch.object(sys, "argv", cmd), redirect_stdout(StringIO()):
                cli.main()
            manifest = load_json(root / "manifest.json")
            snapshot = root / "runs" / manifest["run_id"]
            path = snapshot / "media_streams.json"
            legs = load_json(path)
            leg = next(r for r in legs if r["received_packet_count"])
            for key, value in (("network_lost_packet_count", leg["sent_packet_count"]+1),
                               ("late_discard_count", leg["received_packet_count"]+1),
                               ("reordered_packet_count", leg["received_packet_count"]),
                               ("receiver_jitter_ms", leg["receiver_jitter_ms"] + .25)):
                with self.subTest(field=key):
                    old, leg[key] = leg[key], value
                    path.write_text(json.dumps(legs))
                    manifest["files"][path.name] = digest(path)
                    for dest in (root, snapshot):
                        (dest / "manifest.json").write_text(json.dumps(manifest))
                    with self.assertRaisesRegex(ValueError, "packet count mismatch|receiver jitter"):
                        build_data.load_scenario("enterprise", "Enterprise", root)
                    leg[key] = old

    def conference_cli_inputs(self, folder):
        cfg = load_json(ROOT / "config/extension/enterprise.json")
        cfg.pop("avg_daily_outgoing")
        cfg.pop("duration_model", None)
        cfg.update(sessions=2, categories={"business": 1}, outcomes={"answered": 1}, active_fraction=1)
        cfg["conference"] = dict(enabled=True, min_attendance_ms=200,
            enterprise=dict(selection_probability=1, human_count_range=[3, 3], late_join_probability=1,
                            late_join_delay_ms_range=[500, 500], early_leave_probability=1,
                            leave_before_end_ms_range=[500, 500], rejoin_probability=1, rejoin_gap_ms_range=[500, 500]),
            speech=dict(talk_ms_range=[120, 180], silence_ms_range=[5, 10]),
            media=dict(network_profiles={"wan": {"delay_ms": 30, "jitter_ms": 3, "burst_start_probability": .1}},
                       network_profile_by_role={"employee": {"downlink": "wan"}},
                       codec_weights_by_role={"employee": {"PCMU": 1}}))
        model = load_json(MODEL_PATH)
        model["categories"]["business"]["seconds"] = [6, 6]
        profile, model_path, out = folder / "p.json", folder / "m.json", folder / "published"
        profile.write_text(json.dumps(cfg))
        model_path.write_text(json.dumps(model))
        return ["generate.py", "--config", str(profile), "--model", str(model_path), "--output", str(out),
                "--media-trace"], out


    def test_dashboard_mixed_versions_traces_and_checksums(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            inputs = {}
            modes = ("v1", "v1-traced", "v2", "v2-traced")
            for slug, category in (("enterprise", "business"), ("customer-support", "support")):
                profile = load_json(ROOT / "config/extension" / f"{slug}-conference.json")
                profile.pop("avg_daily_outgoing")
                profile.pop("duration_model", None)
                profile.update(sessions=3, categories={category: 1})
                model = load_json(MODEL_PATH)
                model["categories"][category]["seconds"] = [5, 5]
                for mode in modes:
                    profile["conference"] = {"enabled": mode.startswith("v2")}
                    profile_path, model_path = base / "profile.json", base / "model.json"
                    profile_path.write_text(json.dumps(profile))
                    model_path.write_text(json.dumps(model))
                    out = inputs[slug, mode] = base / f"{slug}-{mode}"
                    cmd = ["generate.py", "--config", str(profile_path), "--model", str(model_path), "--output", str(out)]
                    if mode.endswith("traced"):
                        cmd.append("--media-trace")
                    with patch.object(sys, "argv", cmd), redirect_stdout(StringIO()):
                        cli.main()
                    manifest = load_json(out / "manifest.json")
                    snapshot = out / "runs" / manifest["run_id"]
                    for name, checksum in manifest["files"].items():
                        self.assertEqual(digest(out / name), checksum)
                        self.assertEqual(digest(snapshot / name), checksum)
            with patch.object(build_data, "HERE", base):
                for left in modes:
                    for right in modes:
                        args = ["build_data.py", "--enterprise-root", str(inputs["enterprise",left]),
                                "--customer-support-root", str(inputs["customer-support",right])]
                        with self.subTest(left=left, right=right), patch.object(sys, "argv", args):
                            build_data.main()
                            with patch.object(sys, "argv", args+["--check"]):
                                build_data.main()
                            self.assertFalse((base / "data.js").exists())
                            js = (base / "local" / "data.js").read_text(encoding="utf-8")
                            items = json.loads(js.removeprefix("window.VOIP_DATA = ").removesuffix(";\n"))
                            for d, mode in zip(items,(left,right)):
                                root = inputs[d["id"], mode]
                                manifest, report = (load_json(root / name) for name in ("manifest.json", "validation.json"))
                                self.assertEqual(d["run_id"], manifest["run_id"])
                                metadata = d["provenance"]
                                self.assertEqual((metadata["schema_version"], metadata["seed"], metadata["traced"]),
                                    (manifest["schema_version"], manifest["seed"], mode.endswith("traced")))
                                self.assertEqual(metadata["structural_status"], report["structural_status"])
                                for status, count in metadata["checks"].items():
                                    self.assertEqual(count, sum(c["status"] == status for c in report["configured_vs_observed"].values()))
                                self.assertEqual(len(d["sessions"]), 3)
                                self.assertNotIn("participants", d)
                                self.assertNotIn("conference_decisions", d)
                                if left.startswith("v1") and right.startswith("v1"):
                                    self.assertNotIn("meetings", d)
                                    continue
                                self.assertEqual(len(d["meetings"]), 3)
                                paths = [p for m in d["meetings"].values() for p in m["paths"]]
                                if mode.startswith("v1"):
                                    self.assertFalse(paths)
                                else:
                                    self.assertTrue(paths)
                                    self.assertTrue(all((p["received"] is not None) == mode.endswith("traced") for p in paths))
            root = inputs["customer-support", "v2-traced"]
            m = load_json(root / "manifest.json")
            with (root / "runs" / m["run_id"] / "media_trace.jsonl").open("ab") as f:
                f.write(b"corrupt")
            with self.assertRaisesRegex(ValueError, "Checksum mismatch for media_trace"):
                build_data.bundle(inputs["enterprise", "v2"], root)

    def test_dashboard_normalizes_attendance_and_bounds_speech_size(self):
        users, rows, context, tables = conference_fixture()
        rows[0]["media_duration_ms"] += 200
        context[0]["early_media_duration_ms"] = "200"
        rows.append(dict(rows[0], session_id="busy", call_outcome="busy"))
        context.append(dict(context[0], session_id="busy"))
        meetings = build_data.legacy_meetings(dict(sessions=rows, context=context))
        self.assertEqual([p["spans"] for p in meetings["s1"]["lanes"]], [[dict(start=1000,end=4000)]]*2)
        self.assertEqual(meetings["busy"]["lanes"], [])
        self.assertEqual((rows[1]["caller_id"],rows[1]["callee_id"]), ("a","b"))
        meeting = build_data.conference_meetings(tables)["s1"]
        self.assertEqual((meeting["unique"], meeting["peak"]), (3,3))
        self.assertEqual(len(next(p for p in meeting["lanes"] if p["user"]=="c")["spans"]), 2)
        self.assertEqual(sum(p["sent"] for p in meeting["paths"]), 800)
        spans = [[i,i+1] for i in range(0,9600,2)]
        self.assertEqual(build_data.speech_overlay(spans,0,9600), {"density": [50]*96})

    def test_dashboard_bundle_size_independent_of_packet_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cmd, out = self.conference_cli_inputs(base)
            profile_path = Path(cmd[cmd.index("--config")+1])
            cfg = load_json(profile_path)
            cfg["codecs"] = {"PCMU": 1}
            profile_path.write_text(json.dumps(cfg))
            sizes = []
            support = base / "support"
            users, sessions, context, _ = conference_fixture()
            publish(support, load_json(ROOT / "config/extension/customer-support.json"), load_json(MODEL_PATH),
                    users, sessions, context, {})
            # Same two attempts and participants, ten times the packetization rate.
            for ptime in (20,2):
                model_path = Path(cmd[cmd.index("--model")+1])
                model = load_json(model_path)
                model["codec_packet_ms"]["PCMU"] = ptime
                model_path.write_text(json.dumps(model))
                with patch.object(sys,"argv",cmd), redirect_stdout(StringIO()):
                    cli.main()
                bundle = build_data.bundle(out, support)
                data = json.loads(bundle.removeprefix("window.VOIP_DATA = ").removesuffix(";\n"))[0]
                sizes.append(((out/"media_trace.jsonl").stat().st_size, len(bundle.encode("utf-8")),
                              sum(len(m["paths"]) for m in data["meetings"].values())))
            self.assertGreater(sizes[1][0], 8*sizes[0][0])
            self.assertEqual(sizes[0][2], sizes[1][2])
            self.assertLess(abs(sizes[1][1]-sizes[0][1]), .02*sizes[0][1])


    def test_forced_conference_rejoin_mix_minus_self_and_six_legs(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmd, out = self.conference_cli_inputs(Path(tmp))
            subprocess.run([sys.executable, "-B", *cmd], cwd=ROOT, check=True, capture_output=True)
            sessions = load_json(out / "sessions_v2.json")
            people = load_json(out / "participants.json")
            streams = load_json(out / "media_streams.json")
            events = [json.loads(line) for line in (out / "media_trace.jsonl").read_text().splitlines()]
            for s in sessions:
                self.assertEqual((s["human_participant_count"], s["peak_concurrent_humans"]), (3, 3))
                humans = [p for p in people if p["session_id"] == s["session_id"] and p["user_id"]]
                self.assertEqual(len({p["user_id"] for p in humans}), 3)
                visitor = next(p for p in humans if len(p["attendance_intervals"]) == 2)
                first, second = visitor["attendance_intervals"]
                self.assertLess(s["answer_time"], first["joined_at"])
                self.assertEqual(s["mcu_start_time"], first["joined_at"])
                self.assertLess(first["left_at"], second["joined_at"])
                self.assertLess(second["left_at"], s["end_time"])
                legs = {r["stream_id"]: r for r in streams if r["session_id"] == s["session_id"]}
                self.assertEqual(len(legs), len({r["ssrc"] for r in legs.values()}))
                self.assertEqual([sum(r["start_time"] <= t < r["end_time"] for r in legs.values())
                                  for t in (s["answer_time"], first["joined_at"], first["left_at"],
                                            second["joined_at"], second["left_at"])], [2, 6, 4, 6, 4])
                down = [e for e in events if e["session_id"] == s["session_id"] and e["kind"] == "rtp"
                        and legs[e["stream_id"]]["path_kind"] == "mcu_downlink"]
                self.assertTrue(any(len(e["talker_participant_ids"]) == 2 for e in down))
                self.assertTrue(all(legs[e["stream_id"]]["receiver_participant_id"] not in e["talker_participant_ids"]
                                    for e in down))
                for r in legs.values():
                    self.assertEqual(r["sent_packet_count"], r["received_packet_count"] + r["network_lost_packet_count"])
            metrics = load_json(out / "validation.json")["configured_vs_observed"]
            self.assertEqual(metrics["conference.queue_parity"]["status"], "inapplicable")
            self.assertIsNone(metrics["conference.queue_parity"]["observed"])
            self.assertEqual(metrics["conference.primary_schedule_parity"]["sample_size"], 2)
            self.assertIn("conference.qos.mcu_downlink.wan.receiver_jitter", metrics)
            self.assertGreater(metrics["conference.qos.mcu_downlink.wan.packet_loss"]["observed"], 0)
            manifest = load_json(out / "manifest.json")
            for name, checksum in manifest["files"].items():
                self.assertEqual(digest(out / name), checksum)
                self.assertEqual(digest(out / "runs" / manifest["run_id"] / name), checksum)

    def test_corrupt_conference_trace_or_stream_blocks_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmd, out = self.conference_cli_inputs(Path(tmp))
            with patch.object(sys, "argv", cmd), redirect_stdout(StringIO()):
                cli.main()
            before = (out / "manifest.json").read_bytes()
            for fault, message in (("absence", "packet timing"), ("timestamp", "timestamp"),
                                   ("codec", "codec"), ("loss", "packet count mismatch")):
                def damaged(stage, run_id, cfg, model, settings, tables):
                    write_conference_trace(stage, run_id, cfg, model, settings, tables)
                    visitor = next(p for p in tables["participants"] if len(p["attendance_intervals"]) == 2)
                    leg = next(r for r in tables["media_streams"] if r["sender_participant_id"] == visitor["participant_id"]
                               and r["sender_interval_index"] == 0)
                    if fault == "codec":
                        leg["codec"] = "unknown"
                    elif fault == "loss":
                        leg["network_lost_packet_count"] += 1
                    else:
                        path = stage / "media_trace.jsonl"
                        events = [json.loads(line) for line in path.read_text().splitlines()]
                        packets = [e for e in events if e["stream_id"] == leg["stream_id"] and e["kind"] == "rtp"]
                        if fault == "timestamp":
                            packets[1]["timestamp"] = packets[0]["timestamp"]
                        else:
                            packets[-1]["send_ms"] = round(datetime.fromisoformat(leg["end_time"]).timestamp()*1000)
                        path.write_text("".join(json.dumps(e) + "\n" for e in events))
                errors = StringIO()
                with self.subTest(fault=fault), patch.object(sys, "argv", cmd), redirect_stderr(errors), \
                        patch.object(cli, "write_conference_trace", damaged), self.assertRaises(SystemExit):
                    cli.main()
                self.assertIn(message, errors.getvalue())
                self.assertEqual((out / "manifest.json").read_bytes(), before)
                self.assertEqual(len(list((out / "runs").iterdir())), 1)

    def test_support_conference_queue_parity_same_seed(self):
        cfg = load_json(ROOT / "config/extension/customer-support.json")
        model = load_json(MODEL_PATH)
        def primary(profile):
            rng = RandomStreams.from_seed(profile["seed"])
            users = build_users(profile, model, verify_config(profile, model), rng.roster)
            offered = []
            rows, context = generate(profile, model, users, rng.routing, None, rng, offered_starts=offered)
            return users, offered, rows, context
        base = primary(cfg)
        cfg["conference"] = {"enabled": True}
        users, offered, rows, context = primary(cfg)
        original = queue_ledger(base[2], base[3], base[1])
        settings = conference_settings(cfg, model)
        tables = schedule_conferences(cfg, model, settings, users, rows, context)
        self.assertEqual((users, offered, rows, context), base)
        meetings = build_data.conference_meetings(tables, context)
        queue = {c["session_id"]: c["queue_status"] for c in context}
        sources = {p["participant_id"]: p["user_id"] or "MCU_BRIDGE" for p in tables["participants"]}
        announcements = set()
        for leg in tables["media_streams"]:
            sid = leg["session_id"]
            if leg["phase"] == "early" and queue[sid]:
                announcements.add(queue[sid])
        for sid, meeting in meetings.items():
            raw = [r for r in tables["media_streams"] if r["session_id"] == sid]
            for leg, path in zip(raw, meeting["paths"], strict=True):
                expected = "QUEUE_ANNOUNCEMENT" if queue[sid] and leg["phase"] == "early" else sources[leg["sender_participant_id"]]
                self.assertEqual(path["sender"], expected)
        self.assertEqual(announcements, {"abandoned", "served"})
        checks = conference_checks(cfg, model, settings, users, rows, context, offered, original, tables)
        self.assertEqual(checks["conference.queue_parity"]["status"], "pass")
        self.assertEqual(checks["conference.primary_schedule_parity"]["sample_size"], len(rows))
        self.assertTrue(any(s["session_kind"] == "support_barge_in" for s in tables["sessions_v2"]))
        self.assertEqual({d["session_id"] for d in tables["conference_decisions"]},
                         {c["session_id"] for c in context if c["queue_status"] == "served"})
        self.assertEqual(schedule_conferences(cfg, model, settings, users, rows, context), tables)
        context[0]["queue_wait_ms"] = -1
        with self.assertRaisesRegex(ValueError, "queue_parity"):
            conference_checks(cfg, model, settings, users, rows, context, offered, original, tables)

    def test_supervisor_delay_uses_independent_availability_adjusted_reference(self):
        cfg = load_json(ROOT / "config/extension/customer-support-conference.json")
        model = load_json(MODEL_PATH)
        settings = conference_settings(cfg, model)
        rng = RandomStreams.from_seed(cfg["seed"])
        users = build_users(cfg, model, verify_config(cfg, model), rng.roster)
        offered = []
        rows, context = generate(cfg, model, users, rng.routing, None, rng, offered_starts=offered)
        from voip import scheduler
        original_rng = scheduler.conference_rng
        class MinimumDelay:
            def randint(self, low, high):
                return low
        def biased(*key):
            return MinimumDelay() if key[-1] == "join_delay" else original_rng(*key)
        with patch.object(scheduler, "conference_rng", biased):
            tables = schedule_conferences(cfg, model, settings, users, rows, context)
        with self.assertRaisesRegex(ValueError, "conference.support.join_delay"):
            conference_checks(cfg, model, settings, users, rows, context, offered, queue_ledger(rows, context, offered), tables)

        session = next(s for s in tables["sessions_v2"] if s["session_kind"] == "support_barge_in"
                       and s["connected_duration_ms"] > 31000 and
                       users[users[s["callee_id"]]["reports_to_user_id"]]["role"] == "team_lead")
        lead = users[session["callee_id"]]["reports_to_user_id"]
        rules = deepcopy(settings)
        rules["support"]["supervisor_roles"] = ["team_lead"]
        answer = datetime.fromisoformat(session["answer_time"])
        calendar = LineCalendar(1)
        calendar.reserve(lead, answer, answer + timedelta(seconds=20))
        with patch("voip.validation.on_shift", return_value=True):
            mean, variance = supervisor_delay_reference(cfg, rules, users, session, calendar)
        self.assertEqual(mean, 25000)
        self.assertAlmostEqual(variance, (10001**2-1)/12)

    def test_support_supervisor_fallback_busy_short_and_abandoned(self):
        cfg = load_json(ROOT / "config/extension/customer-support.json")
        cfg["conference"] = dict(enabled=True, support=dict(selection_probability=1, join_after_answer_ms_range=[500,500]))
        model = load_json(MODEL_PATH)
        settings = conference_settings(cfg, model)
        users = {uid: dict(user_id=uid, role=role, reports_to_user_id=parent, active_days="both",
                           active_in_observation=True, active_hours_local=[0,24], user_type="internal")
                 for uid, role, parent in (("a","customer",None), ("b","support_agent","c"), ("c","team_lead","d"),
                                           ("d","support_manager",None), ("e","employee",None))}
        _, rows, details, _ = conference_fixture()
        details[0].update(category="support", queue_status="served", queue_wait_ms=0)
        reserve = dict(rows[0], session_id="other", caller_id="c", callee_id="e")
        ordinary = dict(details[0], session_id="other", category="business", queue_status=None)
        def run(rows, details):
            return schedule_conferences(cfg, model, settings, users, rows, details)["conference_decisions"]
        decision, = run(rows+[reserve], details+[ordinary])
        self.assertEqual([(c["user_id"], c["status"]) for c in decision["candidates"]],
                         [("c", "line_busy"), ("d", "admitted")])
        decision, = run(rows+[reserve | {"callee_id":"d"}], details+[ordinary])
        self.assertEqual(decision["decision"], "no_available_candidate")
        self.assertEqual(run([rows[0] | {"media_duration_ms":500}], details)[0]["decision"], "insufficient_time")
        self.assertEqual(run([rows[0] | {"call_outcome":"canceled","media_duration_ms":0,"packet_count":0}],
                             [details[0] | {"queue_status":"abandoned"}]), [])
        start, end = [datetime.fromisoformat(rows[0][k]) for k in ("start_time","end_time")]
        calendar = primary_calendar(cfg, rows, [details[0] | {"queue_wait_ms":500}])
        self.assertFalse(calendar.fits("a", start, start+timedelta(milliseconds=500)))
        self.assertTrue(calendar.fits("b", start, start+timedelta(milliseconds=500)))
        self.assertFalse(calendar.fits("b", end, end+timedelta(seconds=1)))

    def test_conference_defaults_and_preflight(self):
        model = load_json(MODEL_PATH)
        cfg = load_json(ROOT / "config/extension/customer-support.json")
        original = deepcopy(cfg)
        defaults = conference_settings(cfg, model)
        self.assertEqual(cfg, original)
        self.assertFalse(defaults["enabled"])
        self.assertEqual(defaults["topology"], "audio_mcu")
        self.assertEqual(defaults["enterprise"]["selection_probability"], .15)
        self.assertEqual(defaults["enterprise"]["human_count_range"], [3, 6])
        self.assertEqual(defaults["support"]["selection_probability"], .10)
        self.assertEqual(defaults["support"]["supervisor_roles"], ["team_lead", "support_manager"])
        valid = {"enabled": True, "media": {"network_profiles": {"wan": {"delay_ms": 45}},
                 "network_profile_by_role": {"support_agent": {"downlink": "wan"}},
                 "codec_weights_by_role": {"support_agent": {"PCMU": 2}}}}
        cfg["conference"] = deepcopy(valid)
        verify_config(cfg, model)
        self.assertEqual(cfg["conference"], valid)
        for overrides in (
            {"enabled": 1}, {"topology": "mesh"}, {"enterprise": {"late_join_probability": 1.1}},
            {"support": {"selection_probability": float("nan")}}, {"enterprise": {"human_count_range": [6, 3]}},
            {"enterprise": {"rejoin_gap_ms_range": [1.5, 4]}}, {"support": {"supervisor_roles": ["customer"]}},
            {"enterprise": {"invitee_weights": {"reporting_line": -1}}},
            {"enterprise": {"invitee_weights": {"same_department": float("inf")}}},
            {"media": {"network_profile_by_role": {"support_agent": {"downlink": "missing"}}}},
            {"media": {"network_profiles": {"wan": {"burst_start_probability": 2}}}},
            {"media": {"codec_weights_by_role": {"support_agent": {"PCMU": 0}}}},
            {"media": {"codec_weights_by_role": {"support_agent": {"unknown": 1}}}},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                verify_config(cfg | {"conference": {"enabled": True} | overrides}, model)
        incompatible = deepcopy(model)
        for media in incompatible["compatibility"].values():
            for transport, codecs in media.items():
                media[transport] = [c for c in codecs if c != "PCMU"]
        with self.assertRaisesRegex(ValueError, "compatible conference codec"):
            verify_config(cfg, incompatible)

    def test_v2_publication_repair_and_mixed_dashboard_check(self):
        users, sessions, context, tables = conference_fixture()
        model = load_json(MODEL_PATH)
        cfg = load_json(ROOT / "config/extension/enterprise.json")
        v2 = cfg | {"conference": {"enabled": True}}
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ent, support, dashboard = (base / k for k in ("enterprise", "customer-support", "dashboard"))
            dashboard.mkdir()
            manifest = publish(ent, v2, model, users, sessions, context, {}, conference_tables=tables)
            self.assertEqual(manifest["schema_version"], CONFERENCE_SCHEMA_VERSION)
            self.assertEqual(manifest["authoritative_sessions"], "sessions_v2.json")
            self.assertEqual(manifest["attempt_projection_schema"], SCHEMA_VERSION)
            self.assertEqual(manifest["topology_model"], "audio_mcu/v1")
            snapshot = ent / "runs" / manifest["run_id"]
            for name, checksum in manifest["files"].items():
                self.assertEqual(digest(snapshot / name), checksum)
                self.assertEqual(digest(ent / name), checksum)
            for key in V2_TABLES:
                self.assertEqual(load_json(ent / f"{key}.json"), tables[key])
                (ent / f"{key}.json").unlink()
            (ent / "media_trace.jsonl").write_text("obsolete")
            self.assertEqual(repair_exports(ent), manifest["run_id"])
            self.assertFalse((ent / "media_trace.jsonl").exists())
            for name, checksum in manifest["files"].items():
                self.assertEqual(digest(ent / name), checksum)
            support_cfg = load_json(ROOT / "config/extension/customer-support.json")
            old = publish(support, support_cfg, model, users, sessions, context, {})
            disabled = publish(support, support_cfg | {"conference": {"enabled": False}},
                               model, users, sessions, context, {})
            self.assertEqual(old["files"], disabled["files"])
            self.assertEqual(old["profile_sha256"], disabled["profile_sha256"])
            self.assertEqual(set(old), set(disabled))
            with patch.object(build_data, "HERE", dashboard):
                args = ["build_data.py", "--enterprise-root", str(ent), "--customer-support-root", str(support)]
                with patch.object(sys, "argv", args):
                    build_data.main()
                with patch.object(sys, "argv", args + ["--check"]):
                    build_data.main()
            result = build_data.load_scenario("enterprise", "Enterprise", ent)
            self.assertEqual(result["participants"], tables["participants"])
            for root, changes, current in ((ent, cfg, manifest), (support, support_cfg | {"conference": {"enabled": True}}, disabled)):
                before = set((root / "runs").iterdir())
                with self.assertRaisesRegex(ValueError, "belongs to schema"):
                    publish(root, changes, model, users, sessions, context, {},
                            conference_tables=tables if root == support else None)
                self.assertEqual(load_json(root / "manifest.json"), current)
                self.assertEqual(set((root / "runs").iterdir()), before)

            # Recoverable interruption between snapshot rename and manifest replacement.
            (ent / "manifest.json").unlink()
            with self.assertRaisesRegex(ValueError, "belongs to schema"):
                publish(ent, cfg, model, users, sessions, context, {})
            (ent / "manifest.json").write_bytes((snapshot / "manifest.json").read_bytes())

            path = snapshot / "media_streams.json"
            bad = deepcopy(tables["media_streams"])
            bad[0]["sender_participant_id"] = "unknown"
            path.write_text(json.dumps(bad))
            with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
                build_data.load_scenario("enterprise", "Enterprise", ent)
            with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
                repair_exports(ent)
            self.assertEqual(digest(ent / path.name), manifest["files"][path.name])
            manifest["files"][path.name] = digest(path)
            for root in (snapshot, ent):
                (root / "manifest.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "Invalid media stream"):
                build_data.load_scenario("enterprise", "Enterprise", ent)
            with self.assertRaisesRegex(ValueError, "Invalid media stream"):
                repair_exports(ent)
            del manifest["files"]["participants.json"]
            (ent / "manifest.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "file set"):
                build_data.load_scenario("enterprise", "Enterprise", ent)

    def test_v2_publication_rejects_invalid_references_and_intervals(self):
        users, sessions, context, original = conference_fixture()
        cfg = load_json(ROOT / "config/extension/enterprise.json") | {"conference": {"enabled": True}}
        model = load_json(MODEL_PATH)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for table, key, value in (
                ("sessions_v2", "session_id", "missing"), ("participants", "user_id", "unknown"),
                ("participants", "session_id", "missing"), ("media_streams", "sender_interval_index", 9),
                ("media_streams", "network_profile_id", "unknown"), ("media_streams", "received_packet_count", 0),
                ("conference_decisions", "session_id", "missing"), ("conference_decisions", "conference_id", "missing"),
                ("participants", "attendance_intervals", [dict(interval_index=0, joined_at=sessions[0]["end_time"],
                                                               left_at=sessions[0]["end_time"])]),
            ):
                tables = deepcopy(original)
                tables[table][0][key] = value
                with self.subTest(table=table, key=key), self.assertRaises(ValueError):
                    publish(root, cfg, model, users, sessions, context, {}, conference_tables=tables)
                self.assertFalse((root / "manifest.json").exists())

    def test_conference_cli_zero_conferences(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = load_json(ROOT / "config/extension/enterprise.json")
            cfg.pop("avg_daily_outgoing")
            cfg.update(sessions=3, outcomes={"busy": 1}, conference={"enabled": True})
            profile, out = root / "profile.json", root / "published"
            profile.write_text(json.dumps(cfg))
            subprocess.run([sys.executable, "-B", str(ROOT / "generate.py"), "--config", str(profile),
                            "--output", str(out)], check=True, capture_output=True)
            for name in ("conference_decisions", "media_streams"):
                self.assertEqual((out / f"{name}.json").read_text(), "[]\n")
            data = build_data.load_scenario("enterprise", "Enterprise", out)
            self.assertEqual(len(data["sessions_v2"]), 3)
            self.assertTrue(all(s["conference_id"] is None for s in data["sessions_v2"]))
            self.assertEqual(len(data["participants"]), 6)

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
                    manifest = load_json(dest / "manifest.json")
                    self.assertEqual(manifest["schema_version"], SCHEMA_VERSION)
                    self.assertEqual(manifest["profile_sha256"], V1_PROFILE_HASHES[extension, slug])
                    actual = {name: digest(dest / name) for name in manifest["files"]}
                    self.assertEqual(actual, manifest["files"])
                    signature = hashlib.sha256(json.dumps(actual, sort_keys=True).encode()).hexdigest()
                    self.assertEqual(signature, V1_HASHES[extension, slug][0 if os.name == "nt" else 1])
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
            with self.assertRaisesRegex(ValueError, "Transit delay"):
                trace_checks(snapshot / "media_trace.jsonl", clean, model, rows, [{} for _ in rows], manifest["run_id"])
            # Keep every transit delay feasible while testing statistical loss/jitter failures.
            wrong = trace_checks(snapshot / "media_trace.jsonl", dict(cfg, trace_network={"jitter_ms": 48}), model, rows, [{} for _ in rows],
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
