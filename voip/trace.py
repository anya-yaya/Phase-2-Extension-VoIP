"""Optional RTP events and receiver summaries for direct and MCU media paths."""

import json
import random
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime
from .config import finite_number
from .population import conference_rng
from .session import time_ms

DEFAULT_NETWORK = {
    "delay_ms": 25, "jitter_ms": 0, "burst_start_probability": 0,
    "burst_end_probability": 1, "playout_delay_ms": 100,
}
MAX_TIMING_MS = 3_600_000
MAX_RTP_VALUE = 2**32 - 1


def v1_stream_rng(seed, session_id, phase, direction):
    rng = random.Random(f"{seed}:trace:{session_id}:{phase}:{direction}")
    return rng, rng.getrandbits(16), rng.getrandbits(32)


class TraceWriter:
    def __init__(self, cfg, model, sessions, context):
        self.seed = cfg["seed"]
        self.model = model
        self.rows = sessions
        self.context = context
        overrides = cfg.get("trace_network", {})
        if not isinstance(overrides, dict) or overrides.keys() - DEFAULT_NETWORK.keys():
            raise ValueError("Unknown trace_network setting")
        self.network = DEFAULT_NETWORK | overrides
        for key, value in self.network.items():
            maximum = 1 if key.endswith("probability") else MAX_TIMING_MS
            if not finite_number(value) or not 0 <= value <= maximum:
                raise ValueError(f"trace_network.{key} must be between 0 and {maximum}")

    def __call__(self, stage, run_id):
        with (stage / "media_trace.jsonl").open("w", encoding="utf-8") as output:
            for row, detail in zip(self.rows, self.context, strict=True):
                if not row["packet_count"]:
                    continue
                codec = row["codec"]
                fmt = self.model.get("rtp_formats", {}).get(codec, {})
                ptime = self.model["codec_packet_ms"][codec]
                hz, payload, frame = (fmt.get(k) for k in ("clock_hz", "payload_type", "frame_ms"))
                if (type(hz) is not int or not 0 < hz <= MAX_RTP_VALUE
                        or type(payload) is not int or not 0 <= payload <= 127
                        or not finite_number(frame) or frame <= 0
                        or ptime % frame or hz * ptime % 1000):
                    raise ValueError(f"Invalid or missing rtp_formats for {codec}")
                early = detail.get("early_media_duration_ms", 0)
                connected = row["media_duration_ms"] - early
                start = round(datetime.fromisoformat(row["start_time"]).timestamp() * 1000)
                connected_start = start + row["duration_ms"] - connected
                early_start = start if detail.get("queue_status") else connected_start - row["ring_duration_ms"]
                for phase, direction, begin, duration in (
                    ("early", "callee_to_caller", early_start, early),
                    ("connected", "caller_to_callee", connected_start, connected),
                    ("connected", "callee_to_caller", connected_start, connected),
                ):
                    if duration:
                        key = dict(schema_version=1, run_id=run_id, session_id=row["session_id"],
                                   phase=phase, direction=direction)
                        for event in self.stream(key, begin, duration, ptime, hz, payload):
                            output.write(json.dumps(key | event, separators=(",", ":")) + "\n")

    def stream(self, key, begin, duration, ptime, hz, payload, *, network=None, rng=None, ssrc=None):
        network = self.network if network is None else network
        if (network["delay_ms"] + network["jitter_ms"]) * hz > MAX_RTP_VALUE * 1000:
            raise ValueError(f"trace_network delay_ms + jitter_ms exceeds the RTP tick range at {hz} Hz")
        if rng is None:
            rng, seq, timestamp = v1_stream_rng(self.seed, key["session_id"], key["phase"], key["direction"])
        else:
            seq, timestamp = rng.getrandbits(16), rng.getrandbits(32)
        if ssrc is None:
            ssrc = rng.getrandbits(32)
        arriving = []
        burst = False
        count = duration // ptime
        for index in range(count):
            offset = index * ptime
            sent = begin + offset
            if burst:
                burst = rng.random() >= network["burst_end_probability"]
            else:
                burst = rng.random() < network["burst_start_probability"]
            received = None
            late = False
            if not burst:
                delay = max(0, round(network["delay_ms"] + rng.uniform(-network["jitter_ms"],
                                                                         network["jitter_ms"])))
                received = sent + delay
                late = delay > network["playout_delay_ms"]
                arriving.append((received, index, delay * hz / 1000))
            yield dict(kind="rtp", ssrc=ssrc, payload_type=payload, clock_hz=hz,
                       sequence=(seq + index) % 65536, timestamp=(timestamp + offset * hz // 1000) % 2**32,
                       send_ms=sent, arrival_ms=received, lost=burst, late_discard=late)

        jitter = 0.0
        previous = None
        highest = -1
        reordered = late_packets = 0
        lowest = count
        for arrival, index, transit in sorted(arriving):
            if previous is not None:
                jitter += (abs(transit - previous) - jitter) / 16
            previous = transit
            reordered += index < highest
            lowest = min(lowest, index)
            highest = max(highest, index)
            late_packets += arrival > begin + index * ptime + network["playout_delay_ms"]
        # Count unique arrivals over the observed sequence span, regardless of arrival order.
        expected = highest - lowest + 1 if arriving else 0
        missing = expected - len(arriving)
        yield dict(kind="receiver_summary", ssrc=ssrc, clock_hz=hz, sent=count, received=len(arriving),
                   network_lost=count - len(arriving), reordered=reordered, late_discarded=late_packets,
                   rtcp_extended_highest_sequence=seq + highest if arriving else None,
                   rtcp_cumulative_lost=missing if arriving else None,
                   rtcp_fraction_lost=min(255, max(0, missing) * 256 // expected) if expected else None,
                   rtcp_jitter_ticks=int(jitter) if arriving else None)


class SpeechSources:
    """Index half-open speech intervals once; a downlink carries one mix per packet."""
    def __init__(self, participants):
        self.bounds = defaultdict(dict)
        for p in participants:
            if p["endpoint_kind"] == "human":
                self.bounds[p["session_id"]][p["participant_id"]] = [
                    time_ms(spurt[key]) for spurt in p["talk_spurts"] for key in ("start_time", "end_time")]

    def at(self, leg, stamp):
        if leg["phase"] == "early":
            return []
        speakers = self.bounds[leg["session_id"]]
        if leg["path_kind"] == "mcu_downlink":
            candidates = (pid for pid in speakers if pid != leg["receiver_participant_id"])
        else:
            candidates = [leg["sender_participant_id"]]
        return sorted(pid for pid in candidates if bisect_right(speakers[pid], stamp) % 2)


def write_conference_trace(stage, run_id, cfg, model, settings, tables):
    writer = TraceWriter(cfg, model, [], [])
    speech = SpeechSources(tables["participants"])
    user_ids = {p["participant_id"]: p["user_id"] for p in tables["participants"]}
    with (stage / "media_trace.jsonl").open("w", encoding="utf-8") as out:
        for leg in tables["media_streams"]:
            key = dict(schema_version=2, run_id=run_id, session_id=leg["session_id"], stream_id=leg["stream_id"])
            network = settings["media"]["network_profiles"][leg["network_profile_id"]]
            uid = user_ids[leg["sender_participant_id"]] or user_ids[leg["receiver_participant_id"]]
            rng = conference_rng(cfg["seed"], leg["session_id"], uid, "rtp/" + leg["stream_id"])
            begin = time_ms(leg["start_time"])
            for event in writer.stream(key, begin, time_ms(leg["end_time"]) - begin, leg["ptime_ms"],
                                       leg["clock_hz"], leg["payload_type"], network=network, rng=rng, ssrc=leg["ssrc"]):
                if event["kind"] == "rtp":
                    event["talker_participant_ids"] = speech.at(leg, event["send_ms"])
                    if leg["path_kind"] == "mcu_downlink":
                        event["talker_basis"] = "scheduled_source_activity"
                else:
                    ticks = event["rtcp_jitter_ticks"]
                    leg.update(received_packet_count=event["received"], network_lost_packet_count=event["network_lost"],
                               reordered_packet_count=event["reordered"], late_discard_count=event["late_discarded"],
                               receiver_jitter_ticks=ticks,
                               receiver_jitter_ms=None if ticks is None else ticks * 1000 / leg["clock_hz"])
                out.write(json.dumps(key | event, separators=(",", ":")) + "\n")
