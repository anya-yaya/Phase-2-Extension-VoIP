from datetime import timedelta
import math
from .domain import SessionRecord, iso_utc
from .config import choose, combine, duration_quantile, media_options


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
