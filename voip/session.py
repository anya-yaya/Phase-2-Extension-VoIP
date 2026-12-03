from collections import defaultdict, Counter
from datetime import datetime, timedelta
import math
from .domain import SessionRecord, iso_utc
from .config import choose, combine, duration_quantile, media_options
from .population import conference_rng


def duration_seconds(cfg, category, rng):
    low, high = category["seconds"]
    settings = cfg.get("duration_model")
    if settings is None:
        return rng.randint(low, high)
    if settings["kind"] == "lomax":
        shape, scale = settings["shape"], settings["scale_seconds"]
        cdf_low, cdf_high = [1 - (1 + value / scale) ** -shape for value in (low, high)]
        if cdf_low == cdf_high or cdf_high == 1:
            return duration_quantile(settings, (low, high), rng.random())
        return scale * ((1 - rng.uniform(cdf_low, cdf_high)) ** (-1 / shape) - 1)
    if settings["kind"] == "lognormal":
        if settings["sigma"] == 0:
            return settings["median_seconds"]
        # Limit the support-time model to the category's configured duration range.
        for _ in range(200):
            try:
                draw = rng.lognormvariate(math.log(settings["median_seconds"]), settings["sigma"])
            except OverflowError:
                break
            if low <= draw <= high:
                return draw
        return duration_quantile(settings, (low, high), rng.random())
    raise ValueError("Unknown duration model")


def build_session(uid, stamp, decision, cfg, model, rng, audit, early_rng, duration_rng):
    return record(uid, decision.caller, decision.callee, stamp, model["categories"][decision.category],
                  decision.pattern, cfg, model, rng, audit, decision.service, early_rng, duration_rng)


def record(uid, caller, callee, stamp, category, pattern, cfg, model, rng, audit, service, early_rng,
           duration_rng=None):
    duration_rng = duration_rng or rng
    signaling = choose(rng, combine(cfg["signaling"], category["signaling"]), audit, "signaling")
    outcome = (service["outcome"] if service else
               choose(rng, combine(cfg["outcomes"], category["outcome"]), audit, "outcome"))
    setup = rng.randint(300, 900)
    ring = 0
    connected_ms = connected_packets = early_ms = early_packets = 0
    medium = codec = wav = None
    encryption = "not_applicable"
    if outcome in {"answered", "rejected", "no_answer", "canceled"}:
        limits = (15000, 30000) if outcome == "no_answer" else (300, 6500)
        ring = rng.randint(*limits)
    if service:
        setup, ring = service["wait_ms"], service["ring_ms"]
    early_window = 0
    if early_rng is not None and signaling == "SIP":
        early = cfg["early_media"]
        window, probability = (
            (setup, early["queue_announcement_probability"]) if service
            else (ring, early["ringback_probability"])
        )
        if window and early_rng.random() < probability:
            early_window = min(window, early["max_duration_ms"])
    if outcome == "answered" or early_window:
        options = media_options(cfg, model, category, signaling,
                               None if outcome == "answered" else early_window)
        if outcome == "answered" and not options:
            raise ValueError(f"No compatible media for answered {signaling} call")
        if options:
            media_rng = rng if outcome == "answered" else early_rng
            medium = choose(media_rng, {key: cfg["media"][key] for key in options}, audit, "media")
            codec = choose(media_rng, options[medium], audit, "codec")
            encryption = "encrypted" if medium == "SRTP" else "unencrypted"
            interval = model["codec_packet_ms"][codec]
            early_packets = early_window // interval
            early_ms = early_packets * interval
    if outcome == "answered":
        seconds = duration_seconds(cfg, category, duration_rng) * model["patterns"][pattern]
        frames = max(1, round(seconds * 1000 / interval))
        connected_ms, connected_packets = frames * interval, 2 * frames
        wav = f"audio/{uid}.wav"
    duration = setup + ring + connected_ms
    session = SessionRecord(
        session_id=uid, caller_id=caller["user_id"], callee_id=callee["user_id"],
        caller_ip=caller["ip_address"], callee_ip=callee["ip_address"], start_time=iso_utc(stamp),
        end_time=iso_utc(stamp + timedelta(milliseconds=duration)), duration_ms=duration,
        media_duration_ms=connected_ms + early_ms, ring_duration_ms=ring,
        signaling_protocol=signaling, signaling_available=False, media_protocol=medium,
        codec=codec, call_outcome=outcome, media_encryption_status=encryption,
        packet_count=connected_packets + early_packets, wav_file_ref=wav,
    ).export()
    return session, early_ms, early_packets


def time_ms(value):
    return round(datetime.fromisoformat(value).timestamp() * 1000)


def speech_spurts(intervals, speech, rng):
    result = []
    for interval in intervals:
        start = datetime.fromisoformat(interval["joined_at"])
        end = datetime.fromisoformat(interval["left_at"])
        cursor = start + timedelta(milliseconds=rng.randint(0, speech["silence_ms_range"][1]))
        while cursor < end:
            stop = min(end, cursor + timedelta(milliseconds=rng.randint(*speech["talk_ms_range"])))
            result.append(dict(interval_index=interval["interval_index"], start_time=iso_utc(cursor),
                               end_time=iso_utc(stop)))
            cursor = stop + timedelta(milliseconds=rng.randint(*speech["silence_ms_range"]))
    return result


def conference_media(cfg, model, settings, users, sessions, details, tables):
    roster, original = defaultdict(list), defaultdict(list)
    for p in tables["participants"]:
        roster[p["session_id"]].append(p)
    for stream in tables["media_streams"]:
        original[stream["session_id"]].append(stream)
    result = []
    media = settings["media"]
    for s, row in zip(tables["sessions_v2"], sessions, strict=True):
        sid = s["session_id"]
        people = roster[sid]
        mcu = s["mcu_start_time"]
        legs = []
        clocks = Counter()
        for p in people:
            p["talk_spurts"] = speech_spurts(p["attendance_intervals"], settings["speech"],
                conference_rng(cfg["seed"], sid, p["user_id"], "speech"))
            for i in p["attendance_intervals"]:
                clocks[i["joined_at"]] += 1
                clocks[i["left_at"]] -= 1
        occupied = peak = 0
        for t in sorted(clocks):
            occupied += clocks[t]
            peak = max(peak, occupied)
        s["peak_concurrent_humans"] = peak
        for leg in original[sid]:
            if mcu and leg["phase"] == "connected":
                if leg["start_time"] == mcu:
                    continue
                leg["end_time"] = mcu
            legs.append(leg)
        if mcu:
            support = s["session_kind"] == "support_barge_in"
            people[0]["session_role"], people[1]["session_role"] = ("customer", "agent") if support else ("host", "invitee")
            bridge = f"{sid}/MCU"
            tables["participants"].append(dict(participant_id=bridge, session_id=sid, user_id=None,
                endpoint_kind="MCU_BRIDGE", session_role="bridge", can_send=True, can_receive=True,
                attendance_intervals=[dict(interval_index=0, joined_at=mcu, left_at=s["end_time"])], talk_spurts=[]))
            rule = model["categories"][details[sid]["category"]]
            options = media_options(cfg, model, rule, row["signaling_protocol"])[row["media_protocol"]]
            for p in people:
                uid, pid = p["user_id"], p["participant_id"]
                role = users[uid]["role"]
                weights = media["codec_weights_by_role"].get(role)
                codecs = ({c: w * weights.get(c, 0) for c, w in options.items()} if weights else options)
                paths = media["network_profile_by_role"].get(role, {})
                for i in p["attendance_intervals"]:
                    start = max(mcu, i["joined_at"])
                    for direction in ("uplink", "downlink"):
                        up = direction == "uplink"
                        index = i["interval_index"]
                        stream_id = f"{pid}/{index}/{direction}"
                        codec = choose(conference_rng(cfg["seed"], sid, uid, f"codec/{index}/{direction}"), codecs)
                        fmt = model["rtp_formats"][codec]
                        legs.append(dict(stream_id=stream_id, session_id=sid, sender_participant_id=pid if up else bridge,
                            receiver_participant_id=bridge if up else pid, sender_interval_index=index if up else 0,
                            receiver_interval_index=0 if up else index, phase="connected", path_kind="mcu_" + direction,
                            start_time=start, end_time=i["left_at"], codec=codec, media_protocol=row["media_protocol"],
                            network_profile_id=paths.get(direction, "default"), ptime_ms=model["codec_packet_ms"][codec],
                            clock_hz=fmt["clock_hz"], payload_type=fmt["payload_type"], received_packet_count=None,
                            network_lost_packet_count=None, late_discard_count=None, reordered_packet_count=None,
                            receiver_jitter_ticks=None, receiver_jitter_ms=None, estimated_mos=None, mos_model_id=None))
        used_ssrcs = set()
        human_ids = {p["participant_id"]: p["user_id"] for p in people}
        for leg in legs:
            uid = human_ids.get(leg["sender_participant_id"]) or human_ids[leg["receiver_participant_id"]]
            rng = conference_rng(cfg["seed"], sid, uid, "ssrc/" + leg["stream_id"])
            ssrc = rng.getrandbits(32)
            while ssrc in used_ssrcs:
                ssrc = rng.getrandbits(32)
            used_ssrcs.add(ssrc)
            leg["ssrc"] = ssrc
            leg["sent_packet_count"] = (time_ms(leg["end_time"]) - time_ms(leg["start_time"])) // leg["ptime_ms"]
        s["sent_packet_count"] = sum(r["sent_packet_count"] for r in legs)
        result.extend(legs)
    tables["media_streams"] = result
