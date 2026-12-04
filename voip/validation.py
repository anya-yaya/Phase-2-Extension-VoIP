from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from statistics import fmean, median, pstdev, stdev
import ipaddress
import math
import json
import random
from itertools import accumulate, groupby
from .domain import FIELDS, iso_utc, validate_sidecars
from .config import (
    GRAPH_REVIEW_GROUPS, GRAPH_REVIEW_METRICS, RETRY_OUTCOMES, clock_zone,
    category_hours, combine, configured_hours, duration_quantile, media_options, outgoing_limit, session_target,
)
from .population import conference_rng, enterprise_invitees, reporting_relation, supervisor_candidates
from .scheduler import LineCalendar, SupportQueue, primary_calendar, on_shift
from .session import time_ms
from .trace import DEFAULT_NETWORK, SpeechSources, v1_stream_rng


def validate(cfg, model, users, sessions, context, *, offered_starts=None, configured_metrics=None):
    target = session_target(cfg)
    if target <= 0 or len(sessions) != target or len(context) != target:
        raise ValueError(f"Expected {target} session and context rows, got {len(sessions)} and {len(context)}")
    if Counter(u["role"] for u in users.values()) != Counter(cfg["population"]):
        raise ValueError("Roster role counts differ from the configured population")
    expected_context = {"session_id", "category", "pattern", "relationship",
                        "parent_session_id", "prior_pair_calls"}
    if "queue" in cfg or "hierarchy" in cfg:
        expected_context.update(("reporting_relation", "queue_wait_ms", "queue_status"))
    if "early_media" in cfg:
        expected_context.update(("early_media_duration_ms", "early_media_packet_count"))
    seen = {}
    metadata = {}
    history_index = {}
    used_parents = set()
    last_queue_offer = {}
    counts = Counter()
    pair_counts = Counter()
    zone = clock_zone(cfg["timezone"])
    start = datetime.combine(date.fromisoformat(cfg["start_date"]), time(), zone)
    stop = start + timedelta(days=cfg["days"])
    if len({u["ip_address"] for u in users.values()}) != len(users):
        raise ValueError("User addresses must be unique")
    for uid, user in users.items():
        if user["user_id"] != uid:
            raise ValueError(f"Roster key differs from user_id for {uid}")
        contacts = user["frequent_contacts"]
        if uid in contacts or len(set(contacts)) != len(contacts) or set(contacts) - users.keys():
            raise ValueError(f"Invalid frequent contact list for {uid}")
        network = ipaddress.ip_network(cfg["network"][user["user_type"]])
        address = ipaddress.ip_address(user["ip_address"])
        if address not in network or address in (network.network_address, network.broadcast_address):
            raise ValueError(f"Invalid address for {uid}")
        ancestors = {uid}
        supervisor = user.get("reports_to_user_id")
        while supervisor:
            if supervisor in ancestors or supervisor not in users:
                raise ValueError(f"Invalid organizational hierarchy for {uid}")
            ancestors.add(supervisor)
            supervisor = users[supervisor].get("reports_to_user_id")
    calendar = LineCalendar(cfg.get("line_capacity", 1))
    roster = SupportQueue(cfg, users, None) if "queue" in cfg else None
    queue_free = {}
    customer_free = {}
    extended = "hierarchy" in cfg or roster is not None
    for row, detail in zip(sessions, context, strict=True):
        if list(row) != FIELDS or not expected_context.issubset(detail):
            raise ValueError("Invalid session or context schema")
        uid = row["session_id"]
        a, b = row["caller_id"], row["callee_id"]
        begin, end = [datetime.fromisoformat(row[key]) for key in ("start_time", "end_time")]
        total, media, ring, packets = [row[key] for key in (
            "duration_ms", "media_duration_ms", "ring_duration_ms", "packet_count")]
        answered = row["call_outcome"] == "answered"
        protocol, codec = row["media_protocol"], row["codec"]
        early = detail.get("early_media_duration_ms", 0)
        early_packets = detail.get("early_media_packet_count", 0)
        if any(type(x) is not int or x < 0 for x in (total, media, ring, packets, early, early_packets)):
            raise ValueError(f"Invalid timing or packet count for {uid}")
        if (uid in seen or detail["session_id"] != uid or a == b
                or a not in users or b not in users or row["caller_ip"] != users[a]["ip_address"]
                or row["callee_ip"] != users[b]["ip_address"]
                or not users[a]["active_in_observation"] or not users[b]["active_in_observation"]
                or row["start_time"] != iso_utc(begin) or row["end_time"] != iso_utc(end)
                or not start <= begin < end <= stop or end - begin != timedelta(milliseconds=total)
                or early > media or early_packets > packets
                or media - early + ring > total or row["signaling_available"] is not False
                or not cfg["signaling"].get(row["signaling_protocol"], 0)
                or not cfg["outcomes"].get(row["call_outcome"], 0)):
            raise ValueError(f"Invalid session core for {uid}")
        category = detail["category"]
        if not cfg["categories"].get(category, 0):
            raise ValueError(f"Disabled category for {uid}")
        rule = model["categories"][category]
        if not rule["signaling"].get(row["signaling_protocol"], 1):
            raise ValueError(f"Disabled signaling for {uid} in {category}")
        queue_status = detail.get("queue_status")
        wait = detail.get("queue_wait_ms")
        queued = roster is not None and category == "support"
        if extended and detail.get("reporting_relation") != reporting_relation(users[a], users[b]):
            raise ValueError(f"Invalid reporting_relation for {uid}")
        if queued:
            if (queue_status not in ("served", "abandoned") or detail.get("relationship") != "customer_support"
                    or type(wait) is not int or wait < 0):
                raise ValueError(f"Invalid queue context for {uid}")
        elif not rule["outcome"].get(row["call_outcome"], 1):
            raise ValueError(f"Disabled outcome for {uid} in {category}")
        elif queue_status is not None or wait is not None:
            raise ValueError(f"Unexpected queue fields for {uid}")
        connected = media - early
        if answered != bool(connected) or row["wav_file_ref"] != (f"audio/{uid}.wav" if answered else None):
            raise ValueError(f"Invalid connected media for {uid}")
        if early:
            rules = cfg.get("early_media")
            window = detail["queue_wait_ms"] if queued else ring
            probability = "queue_announcement_probability" if queued else "ringback_probability"
            if (not rules or not rules[probability] or row["signaling_protocol"] != "SIP"
                    or type(window) is not int or early > min(window, rules["max_duration_ms"])):
                raise ValueError(f"Invalid early media window for {uid}")
        if media:
            interval = model["codec_packet_ms"].get(codec)
            if (not interval or not cfg["media"].get(protocol, 0) or not cfg["codecs"].get(codec, 0)
                    or not rule["codecs"].get(codec, 1)
                    or codec not in model["compatibility"][row["signaling_protocol"]].get(protocol, [])
                    or early % interval or connected % interval or early_packets != early // interval
                    or packets != early_packets + 2 * (connected // interval)
                    or row["media_encryption_status"] != ("encrypted" if protocol == "SRTP" else "unencrypted")):
                raise ValueError(f"Invalid media for {uid}")
        elif packets or protocol is not None or codec is not None or row["media_encryption_status"] != "not_applicable":
            raise ValueError(f"Unexpected media fields for {uid}")
        parent = detail["parent_session_id"]
        pattern = detail["pattern"]
        pair = tuple(sorted((a, b)))
        if (detail["prior_pair_calls"] != pair_counts[pair] or pattern not in model["patterns"]
                or not cfg["relationships"].get(detail["relationship"], 0)
                or bool(parent) != (pattern in {"return", "retry"})):
            raise ValueError(f"Invalid context for {uid}")
        if queued:
            expected = "retry" if parent else ("burst" if begin.astimezone(zone).hour in cfg["peak_hours"] else "routine")
            if pattern != expected:
                raise ValueError(f"Ineligible queue pattern for {uid}")
        elif not parent:
            behavior = model["behavior"][users[a]["behavior_profile"]]
            if not rule["patterns"].get(pattern) or not behavior.get(pattern, 1):
                raise ValueError(f"Ineligible category pattern for {uid}")
        if parent:
            previous = seen.get(parent)
            expected_roles = (b, a) if pattern == "return" else (a, b)
            queue_redial = queue_status is not None and pattern == "retry"
            parent_outcomes = ({"answered"} if pattern == "return" else
                               {"canceled"} if queue_redial else RETRY_OUTCOMES)
            if (not previous or (previous["caller_id"] != a if queue_redial else
                                 (previous["caller_id"], previous["callee_id"]) != expected_roles)
                    or datetime.fromisoformat(previous["end_time"]) > begin
                    or previous["call_outcome"] not in parent_outcomes):
                raise ValueError(f"Invalid parent for {uid}")
            old = metadata[parent]
            if queued:
                gap = begin - datetime.fromisoformat(previous["end_time"])
                if (not cfg["queue"]["redial_probability"] or last_queue_offer.get(a) != parent
                        or old.get("queue_status") != "abandoned"
                        or not timedelta(0) < gap <= timedelta(minutes=cfg["queue"]["redial_window_minutes"])):
                    raise ValueError(f"Ineligible queue retry for {uid}")
            else:
                gap = begin - datetime.fromisoformat(previous["start_time"])
                if (not cfg[f"{pattern}_probability"] or old["category"] != category
                        or old["relationship"] != detail["relationship"] or old["parent_session_id"]
                        or parent in used_parents or len(seen) - history_index[parent] > 40
                        or not timedelta(0) < gap <= timedelta(hours=1)):
                    raise ValueError(f"Ineligible history pattern for {uid}")
                used_parents.add(parent)
        if answered:
            multiplier = model["patterns"][pattern]
            low, high = rule["seconds"]
            settings = cfg.get("duration_model", {})
            if settings.get("sigma") == 0:
                low = high = settings["median_seconds"]
            bounds = [max(1, round(seconds * multiplier * 1000 / interval)) * interval
                      for seconds in (low, high)]
            if not bounds[0] <= connected <= bounds[1]:
                raise ValueError(f"Connected duration {connected} ms outside {bounds} for {uid}")
        calendar.reserve(a, begin, end)
        if queue_status is None:
            calendar.reserve(b, begin, end)
        if queue_status is not None:
            served = queue_status == "served"
            service_start = begin + timedelta(milliseconds=wait)
            if (users[a]["role"] != "customer" or users[b]["role"] != "support_agent"
                    or wait < 0 or wait + ring + connected != total
                    or served != answered or (not served and (ring or row["call_outcome"] != "canceled"))
                    or begin < customer_free.get(a, begin)
                    or (served and service_start < queue_free.get(b, begin))):
                raise ValueError(f"Invalid queue service for {uid}")
            customer_free[a] = end
            if served:
                if users[b] not in roster.staff_at(service_start.astimezone(zone)):
                    raise ValueError(f"Agent outside staffing roster at service start for {uid}")
                queue_free[b] = end + timedelta(seconds=cfg["queue"]["wrap_up_seconds"])
                calendar.reserve(b, service_start, queue_free[b])
        history_index[uid] = len(seen)
        seen[uid] = row
        metadata[uid] = detail
        if queued:
            last_queue_offer[a] = uid
        pair_counts[pair] += 1
        key = (begin.astimezone(zone).date(), a)
        counts[key] += 1
        if counts[key] > outgoing_limit(cfg, users[a]["role"]):
            raise ValueError(f"Daily outgoing limit exceeded for {a}")

    metrics = configured_checks(cfg, model, sessions, context, offered_starts)
    enforce_criteria(metrics)
    if configured_metrics is not None:
        configured_metrics.update(metrics)


def criterion(observed, expected, bounds, unit, denominator, cohort, size, minimum):
    low, high = bounds
    status = "insufficient_sample"
    if size >= minimum:
        status = "pass" if low <= observed <= high else "review"
    return dict(observed=observed, expected=expected, acceptance_range=[low, high],
                unit=unit, denominator=denominator, cohort=cohort, sample_size=size,
                minimum_sample_size=minimum, status=status)


def enforce_criteria(metrics):
    failures = [f"{name}={v['observed']} outside {v['acceptance_range']}"
                for name, v in metrics.items() if v["status"] == "review"]
    if failures:
        raise ValueError("Configured-vs-observed validation failed: " + ", ".join(failures))


def quantile(ordered, p):
    index = (len(ordered) - 1) * p
    lower = int(index)
    return ordered[lower] + (index - lower) * (ordered[math.ceil(index)] - ordered[lower])


def duration_statistics(values, reference, rounding, cohort):
    size = len(values)
    if not size:
        return {name: criterion(None, None, (None, None), "ms", "connected calls", cohort, 0, 30)
                for name in ("mean", "p10", "median", "p90")}
    mean = fmean(reference)
    margin = 4 * pstdev(reference) / math.sqrt(size) + rounding
    results = {"mean": criterion(fmean(values), mean, (max(0, mean - margin), mean + margin),
                                 "ms", "connected calls", cohort, size, 30)}
    # DKW rank band (two-sided alpha .002), plus one packet for quantization.
    rank = math.sqrt(math.log(1000) / (2 * size))
    for name, p in (("p10", .1), ("median", .5), ("p90", .9)):
        low = quantile(reference, max(0, p - rank)) - rounding
        high = quantile(reference, min(1, p + rank)) + rounding
        results[name] = criterion(quantile(values, p), quantile(reference, p),
                                  (max(0, low), high), "ms", "connected calls", cohort, size, 30)
    return results


def duration_checks(cfg, model, sessions, context):
    groups = defaultdict(list)
    for row, detail in zip(sessions, context, strict=True):
        if row["call_outcome"] == "answered":
            connected = row["media_duration_ms"] - detail.get("early_media_duration_ms", 0)
            groups[detail["category"], detail["pattern"]].append((connected, row["codec"]))
    metrics = {}
    mixture = Counter()
    all_values = []
    max_rounding = 0
    for (category, pattern), calls in groups.items():
        values = sorted(ms for ms, _ in calls)
        size = len(values)
        scale = model["patterns"][pattern] * 1000
        rounding = max(model["codec_packet_ms"][codec] for _, codec in calls)
        bounds = model["categories"][category]["seconds"]
        settings = cfg.get("duration_model")
        # Midpoint quadrature of the conditional law, independent of sampled durations.
        reference = [duration_quantile(settings, bounds, (i + .5) / 512) * scale for i in range(512)]
        cohort = f"answered {category}/{pattern}"
        prefix = f"connected_ms.{category}.{pattern}."
        for name, check in duration_statistics(values, reference, rounding, cohort).items():
            metrics[prefix + name] = check
        for value in reference:
            mixture[value] += size
        all_values.extend(values)
        max_rounding = max(rounding, max_rounding)
    support = sorted(mixture)
    cumulative = list(accumulate(mixture[x] for x in support))
    pooled_reference = ([support[bisect_left(cumulative, cumulative[-1] * (i + .5) / 512)]
                         for i in range(512)] if support else [])
    pooled = duration_statistics(sorted(all_values), pooled_reference, max_rounding, "all answered calls")
    metrics.update({f"connected_ms.all.{name}": check for name, check in pooled.items()})
    return metrics


def gap_statistics(times):
    ordered = sorted(times)
    gaps = [(b-a).total_seconds() for a, b in zip(ordered, ordered[1:])]
    return (fmean(gaps), median(gaps)) if gaps else (None, None)


def reference_gap_statistics(cfg, model, target):
    """Sample a mixture of weighted time intervals specified by the profile."""
    open_hours = {k: category_hours(cfg, k, model["categories"][k]) for k in cfg["categories"]}
    intervals, weights = [], []
    for day, hour, weight in configured_hours(cfg):
        mass = weight * sum(w for k, w in cfg["categories"].items() if hour in open_hours[k])
        if not mass:
            continue
        origin = (24 * day + hour) * 3600
        ordinary = 1.
        if "queue" not in cfg:
            if hour in cfg["burst_hours"]:
                intervals.append((origin + 300, 360))
                weights.append(.65 * mass)
                ordinary -= .65
            if hour in cfg["periodic_hours"]:
                for quarter in range(4):
                    intervals.append((origin + 900 * quarter, 120))
                    weights.append(ordinary * .65 * mass / 4)
                ordinary *= .35
        intervals.append((origin, 3300))
        weights.append(ordinary * mass)
    if not intervals:
        raise ValueError("No configured arrival windows")
    cumulative = list(accumulate(weights))
    samples = []
    for i in range(24):
        rng = random.Random(f"gap-reference:{i}")
        draws = rng.choices(intervals, cum_weights=cumulative, k=target)
        seconds = sorted(start + rng.randrange(width) for start, width in draws)
        gaps = [b - a for a, b in zip(seconds, seconds[1:])]
        samples.append((fmean(gaps), median(gaps)))
    return samples


def arrival_checks(cfg, model, sessions, offered_starts):
    target = session_target(cfg)
    references = reference_gap_statistics(cfg, model, target) if target > 1 else []
    metrics = {}
    accepted = [datetime.fromisoformat(row["start_time"]) for row in sessions]
    for key, cohort, times in (("offered", "primary offered arrivals", offered_starts or []),
                               ("accepted", "accepted", accepted)):
        observed = gap_statistics(times)
        for index, name in enumerate(("mean", "median")):
            samples = [r[index] for r in references]
            expected = fmean(samples) if samples else None
            # Accepted traffic also varies with rejection and replacement under capacity limits.
            margin = (4 * stdev(samples) + 1 + (expected * .25 if cohort == "accepted" else 0)
                      if samples else 0)
            bounds = (max(0, expected-margin), expected+margin) if samples else (None, None)
            metrics[f"{key}_gap.{name}"] = criterion(observed[index], expected, bounds, "s",
                "successive gaps including overnight", cohort, max(0, len(times)-1), 30)
    return metrics


def configured_checks(cfg, model, sessions, context, offered_starts):
    size = len(sessions)
    metrics = duration_checks(cfg, model, sessions, context)
    metrics.update(arrival_checks(cfg, model, sessions, offered_starts))
    categories = Counter(detail["category"] for detail in context)
    for name, weight in cfg["categories"].items():
        p = weight / sum(cfg["categories"].values())
        # Five percentage points for eligibility/history effects plus sampling variation.
        margin = .05 + 4 * math.sqrt(p * (1-p) / size)
        metrics[f"category.{name}"] = criterion(categories[name]/size, p,
            (max(0, p-margin), min(1, p+margin)), "share", "accepted attempts", "all", size, 30)
    # Queued outcomes come from staffing and patience. Ordinary outcomes are sampled
    # from category-adjusted weights. Accumulate expectations for the actual final mix.
    queue = [i for i, detail in enumerate(context) if detail.get("queue_status")]
    ordinary = size - len(queue)
    counts = Counter(r["call_outcome"] for r, c in zip(sessions, context) if not c.get("queue_status"))
    totals = Counter(r["call_outcome"] for r in sessions)
    target = cfg.get("queue", {}).get("service_target_share", .8)
    expected = Counter()
    variance = Counter()
    for category, count in categories.items():
        if category == "support":
            count -= len(queue)
        weights = combine(cfg["outcomes"], model["categories"][category]["outcome"])
        if count:
            for outcome, weight in weights.items():
                p = weight / sum(weights.values())
                expected[outcome] += count*p
                variance[outcome] += count*p*(1-p)
    for name in cfg["outcomes"]:
        mean = expected[name]
        margin = max(3, 4 * math.sqrt(variance[name]))
        metrics[f"outcome.{name}"] = criterion(counts[name]/ordinary if ordinary else None,
            mean/ordinary if ordinary else None,
            (max(0, (mean-margin)/ordinary), min(1, (mean+margin)/ordinary)) if ordinary else (0, 1),
            "share", "accepted non-queue attempts", "ordinary", ordinary, 30)
        if queue:
            # The queue contract specifies a lower service share. Slow answers can
            # increase the answered share, so use an interval for the final mixture.
            minimum_served = target * len(queue) if len(queue) >= 30 else 0
            queue_low = minimum_served if name == "answered" else 0
            queue_high = {"answered": len(queue), "canceled": len(queue)-minimum_served}.get(name, 0)
            limits = [(mean + q) / size for q in (queue_low, queue_high)]
            metrics[f"all_outcomes.{name}"] = criterion(totals[name]/size, limits,
                (max(0, limits[0]-margin/size), min(1, limits[1]+margin/size)),
                "share", "all accepted attempts", "ordinary and queued", size, 30)
    if "queue" in cfg:
        window = cfg["queue"]["service_target_seconds"]
        timely = sum(context[i]["queue_status"] == "served" and
                     context[i]["queue_wait_ms"] + sessions[i]["ring_duration_ms"] <= window*1000 for i in queue)
        metrics["queue.service_level"] = criterion(timely/len(queue) if queue else None, target,
            (target, 1), "share", "all queue offers including abandonments",
            f"answered within {window} s of queue entry", len(queue), 30)
    return metrics


def receiver_jitter(arrivals, hz):
    jitter = 0.0
    previous = None
    for _, _, transit in sorted(arrivals):
        ticks = transit * hz / 1000
        if previous is not None:
            jitter += (abs(ticks - previous) - jitter) / 16
        previous = ticks
    return int(jitter) if previous is not None else None


def transit_bounds(network):
    center, spread = network["delay_ms"], network["jitter_ms"]
    return max(0, round(center - spread)), max(0, round(center + spread))


def verify_receiver_summary(key, summary, arrivals, first_seq, sent, hz, deadline):
    received = len(arrivals)
    high = -1
    reordered = 0
    for _, index, _ in sorted(arrivals):
        reordered += index < high
        high = max(high, index)
    span = high - min(index for _, index, _ in arrivals) + 1 if received else 0
    missing = span - received
    expected = dict(sent=sent, received=received, network_lost=sent-received, reordered=reordered,
                    late_discarded=sum(delay > deadline for _, _, delay in arrivals),
                    rtcp_jitter_ticks=receiver_jitter(arrivals, hz),
                    rtcp_extended_highest_sequence=first_seq + high if received else None,
                    rtcp_cumulative_lost=missing if received else None,
                    rtcp_fraction_lost=min(255, missing * 256 // span) if span else None)
    if summary is None or any(k not in summary or type(summary[k]) is not type(v) or summary[k] != v
                              for k, v in expected.items()):
        raise ValueError(f"Receiver summary or packet count mismatch for {key}")
    return expected


def trace_checks(path, cfg, model, sessions, context, run_id):
    network = DEFAULT_NETWORK | cfg.get("trace_network", {})
    delay_min, delay_max = transit_bounds(network)
    amplitude = network["jitter_ms"]
    start = network["burst_start_probability"]
    persistence = 1 - start - network["burst_end_probability"]
    pending = {}
    for row, detail in zip(sessions, context, strict=True):
        if row["packet_count"]:
            fmt = model["rtp_formats"][row["codec"]]
            ptime = model["codec_packet_ms"][row["codec"]]
            early = detail.get("early_media_packet_count", 0)
            connected = (row["packet_count"] - early) // 2
            start_ms = time_ms(row["start_time"])
            answer_ms = start_ms + row["duration_ms"] - (row["media_duration_ms"] - detail.get("early_media_duration_ms", 0))
            early_ms = start_ms if detail.get("queue_status") else answer_ms - row["ring_duration_ms"]
            for phase, direction, count in (("early", "callee_to_caller", early),
                                            ("connected", "caller_to_callee", connected),
                                            ("connected", "callee_to_caller", connected)):
                if count:
                    begin = early_ms if phase == "early" else answer_ms
                    end = answer_ms if phase == "early" else start_ms + row["duration_ms"]
                    if begin < start_ms or begin + count * ptime > end:
                        raise ValueError(f"RTP phase exceeds call bounds for {row['session_id']}")
                    pending[row["session_id"], phase, direction] = (count, fmt, ptime, begin)
    lost = sent = 0
    expected_loss = variance = 0.
    jitter_values, jitter_reference = [], []
    with path.open(encoding="utf-8") as source:
        events = (json.loads(line) for line in source)
        for key, stream in groupby(events, lambda e: (e["session_id"], e["phase"], e["direction"])):
            if key not in pending:
                raise ValueError(f"Unexpected trace stream {key}")
            count, fmt, ptime, next_send = pending.pop(key)
            hz = fmt["clock_hz"]
            tick_step = hz * ptime // 1000
            next_timestamp = next_seq = first_seq = None
            identity_rng, _, _ = v1_stream_rng(cfg["seed"], *key)
            ssrc = identity_rng.getrandbits(32)
            rng = random.Random(f"jitter-reference:{key}")
            arrivals, reference = [], []
            seen = 0
            summary = None
            probability = covariance = 0.
            for event in stream:
                if (event.get("schema_version") != 1 or event["run_id"] != run_id or summary is not None
                        or event.get("clock_hz") != hz):
                    raise ValueError(f"Invalid trace ordering or run for {key}")
                source_id = event.get("ssrc")
                if type(source_id) is not int or source_id != ssrc:
                    raise ValueError(f"Invalid RTP SSRC for {key}")
                if event["kind"] == "receiver_summary":
                    summary = event
                    continue
                if event["kind"] != "rtp" or type(event.get("payload_type")) is not int or event["payload_type"] != fmt["payload_type"]:
                    raise ValueError(f"Invalid RTP event for {key}")
                seq = event.get("sequence")
                if type(seq) is not int or not 0 <= seq < 65536 or (next_seq is not None and seq != next_seq):
                    raise ValueError(f"Invalid RTP sequence for {key}")
                if first_seq is None:
                    first_seq = seq
                next_seq = (seq + 1) % 65536
                stamp, arrival = event["send_ms"], event["arrival_ms"]
                timestamp = event.get("timestamp")
                if (type(timestamp) is not int or not 0 <= timestamp < 2**32
                        or (next_timestamp is not None and timestamp != next_timestamp)):
                    raise ValueError(f"Invalid RTP timestamp progression for {key} at packet {seen}")
                if seen >= count or type(stamp) is not int or stamp != next_send:
                    raise ValueError(f"Invalid RTP send interval for {key} at packet {seen}")
                next_timestamp = (timestamp + tick_step) % 2**32
                next_send = stamp + ptime
                if event["lost"] is not (arrival is None):
                    raise ValueError(f"Inconsistent packet loss for {key}")
                if arrival is not None and (type(arrival) is not int or not delay_min <= arrival-stamp <= delay_max):
                    raise ValueError(f"Transit delay outside configured range for {key}")
                if event["late_discard"] is not (arrival is not None and arrival-stamp > network["playout_delay_ms"]):
                    raise ValueError(f"Invalid late discard for {key}")
                if arrival is not None:
                    arrivals.append((arrival, seen, arrival-stamp))
                    if amplitude:
                        delay = max(0, round(network["delay_ms"] + rng.uniform(-amplitude, amplitude)))
                        reference.append((stamp + delay, seen, delay))
                # Finite-length two-state chain starts healthy for every stream.
                probability = start + persistence * probability
                current_variance = probability * (1-probability)
                covariance *= persistence
                variance += current_variance + 2*covariance
                covariance += current_variance
                expected_loss += probability
                seen += 1
            receiver = verify_receiver_summary(key, summary, arrivals, first_seq, seen, hz, network["playout_delay_ms"])
            if seen != count:
                raise ValueError(f"Receiver summary or packet count mismatch for {key}")
            sent += seen
            lost += receiver["network_lost"]
            ticks = receiver["rtcp_jitter_ticks"]
            if ticks is not None:
                jitter_values.append(ticks * 1000 / hz)
                ref_ticks = receiver_jitter(reference, hz) if amplitude else 0
                jitter_reference.append(ref_ticks * 1000 / hz)
    if pending:
        raise ValueError("Missing RTP streams in staged trace")
    mean_loss = expected_loss / sent if sent else None
    margin = 4 * math.sqrt(max(0, variance)) / sent if sent else 0
    loss_bounds = (max(0, mean_loss-margin), min(1, mean_loss+margin)) if sent else (0, 1)
    size = len(jitter_values)
    reference_mean = fmean(jitter_reference) if size else None
    # Compare independent delay realizations with the same delivery mask, clock,
    # packet timing, rounding and arrival ordering. One terminal estimate per receiver.
    residuals = [a-b for a, b in zip(jitter_values, jitter_reference)]
    jitter_margin = 4 * stdev(residuals) / math.sqrt(size) if amplitude and size > 1 else 0
    jitter_bounds = ((max(0, reference_mean-jitter_margin), reference_mean+jitter_margin)
                     if size else (None, None))
    return {
        "trace.packet_loss": criterion(lost/sent if sent else None, mean_loss, loss_bounds,
            "share", "RTP packets sent", "all directions and phases", sent, 1 if variance == 0 else 30),
        "trace.receiver_jitter": criterion(fmean(jitter_values) if size else None, reference_mean, jitter_bounds,
            "ms", "streams with received packets", "terminal receiver jitter", size, 5 if amplitude else 1),
    }


def graph_metrics(users, sessions):
    edges = Counter(tuple(sorted((r["caller_id"], r["callee_id"]))) for r in sessions)
    adjacency = {uid: set() for uid in users}
    for a, b in edges:
        adjacency[a].add(b)
        adjacency[b].add(a)
    remaining, components = set(users), []
    for root in users:
        if root not in remaining:
            continue
        pending = [root]
        remaining.remove(root)
        size = 0
        while pending:
            uid = pending.pop()
            size += 1
            neighbors = adjacency[uid] & remaining
            remaining.difference_update(neighbors)
            pending.extend(neighbors)
        components.append(size)
    degree = {uid: len(peers) for uid, peers in adjacency.items()}
    groups = {uid: u["community"] for uid, u in users.items()}
    group_degrees = Counter()
    inferred = {uid: uid for uid in users}
    for uid, group in groups.items():
        group_degrees[group] += degree[uid]
    for _ in range(30):
        changes = 0
        for uid in sorted(users):
            labels = Counter(inferred[peer] for peer in adjacency[uid])
            if labels and labels.get(inferred[uid], 0) < max(labels.values()):
                inferred[uid] = min(label for label, count in labels.items() if count == max(labels.values()))
                changes += 1
        if not changes:
            break
    same_group_edges = sum(groups[a] == groups[b] for a, b in edges)
    same_group_calls = sum(count for (a, b), count in edges.items() if groups[a] == groups[b])
    cross_type = sum(count for (a, b), count in edges.items()
                     if users[a]["user_type"] != users[b]["user_type"])
    contact_links = [(uid, other) for uid, u in users.items() for other in u["frequent_contacts"]]
    contact_hits = sum(tuple(sorted(pair)) in edges for pair in contact_links)
    configured_sizes = Counter(groups.values())
    inferred_sizes = Counter(inferred.values())
    intersections = Counter((groups[uid], inferred[uid]) for uid in users)
    possible = math.comb(len(users), 2)
    within_possible = sum(math.comb(size, 2) for size in configured_sizes.values())
    inferred_within = sum(math.comb(size, 2) for size in inferred_sizes.values())
    within_both = sum(math.comb(size, 2) for size in intersections.values())
    # Disagreement means the pair shares a group in exactly one partition.
    agreement = possible - (within_possible + inferred_within - 2 * within_both)
    return {
        "connected_components": len(components), "component_sizes": sorted(components, reverse=True),
        "community_sizes": dict(configured_sizes),
        "inferred_community_sizes": sorted(inferred_sizes.values(), reverse=True),
        "community_pair_agreement": agreement / possible,
        "intra_community_edge_density": same_group_edges / within_possible if within_possible else None,
        "inter_community_edge_density": ((len(edges) - same_group_edges) / (possible - within_possible)
                                         if possible > within_possible else None),
        "degree_histogram": dict(sorted(Counter(degree.values()).items())),
        "average_degree": sum(degree.values()) / len(users),
        "cross_type_call_share": cross_type / len(sessions),
        "intra_community_call_share": same_group_calls / len(sessions),
        "inter_community_call_share": (len(sessions) - same_group_calls) / len(sessions),
        "repeat_call_share": (len(sessions) - len(edges)) / len(sessions),
        "frequent_contact_realization": contact_hits / len(contact_links) if contact_links else None,
        "configured_community_modularity": (
            same_group_edges / len(edges) - sum((d / (2 * len(edges))) ** 2 for d in group_degrees.values())
        ),
    }


def graph_review_result(observed, bounds):
    if bounds is None:
        status = "no_configured_target"
    elif observed is None:
        status = "undefined"
    else:
        status = "within_range" if bounds[0] <= observed <= bounds[1] else "outside_range"
    return {"observed": observed, "target_range": bounds, "status": status}


def report(cfg, users, sessions, context, audit):
    if not sessions or len(context) != len(sessions):
        raise ValueError("Diagnostics require nonempty, paired session and context rows")
    comparisons = {}
    for label, expected in audit["expected"].items():
        observed = audit["observed"][label]
        comparisons[label] = {
            key: {"observed": observed[key], "conditional_expected": round(mean, 2),
                  "outside_3sd_review_band": abs(observed[key] - mean) > max(3, 3 * math.sqrt(audit["variance"][label][key]))}
            for key, mean in expected.items()
        }
    user_mix = {field: dict(Counter(str(u[field]) for u in users.values())) for field in (
        "user_type", "role", "department", "activity_level", "behavior_profile", "active_days")}
    outgoing = Counter(r["caller_id"] for r in sessions)
    activity_by_level = Counter()
    for uid, count in outgoing.items():
        activity_by_level[users[uid]["activity_level"]] += count
    zone = clock_zone(cfg["timezone"])
    local_times = [datetime.fromisoformat(row["start_time"]).astimezone(zone) for row in sessions]
    graph = graph_metrics(users, sessions)
    review_ranges = cfg.get("graph_review_ranges", {})
    graph_review = {name: graph_review_result(graph[name], review_ranges.get(name))
                    for name in GRAPH_REVIEW_METRICS}
    for name in GRAPH_REVIEW_GROUPS:
        observed = {str(key): value for key, value in graph[name].items()}
        targets = review_ranges.get(name, {})
        graph_review[name] = {
            key: graph_review_result(observed.get(key, 0), targets.get(key))
            for key in dict.fromkeys((*observed, *targets))
        }
    daily_outgoing = Counter((row["caller_id"], stamp.date())
                             for row, stamp in zip(sessions, local_times, strict=True))
    outgoing_by_role = Counter()
    daily_max_by_role = Counter()
    for (uid, _), count in daily_outgoing.items():
        role = users[uid]["role"]
        outgoing_by_role[role] += count
        daily_max_by_role[role] = max(daily_max_by_role[role], count)
    diagnostics = {
        "scenario": cfg["org"], "seed": cfg["seed"], "structural_status": "passed",
        "users": len(users), "sessions": len(sessions), "user_mix": user_mix,
        "active_users": sum(u["active_in_observation"] for u in users.values()),
        "outgoing_calls_by_activity": dict(activity_by_level),
        "calls_per_user_per_day": len(sessions) / (len(users) * cfg["days"]),
        "outgoing_call_scale": {
            "requested_avg_daily_outgoing": cfg.get("avg_daily_outgoing"),
            "target_sessions": session_target(cfg),
            "observed_avg_daily_outgoing": len(sessions) / (len(users) * cfg["days"]),
            "default_daily_cap": cfg["max_daily_outgoing"],
            "observed_max_daily_outgoing": max(daily_outgoing.values(), default=0),
            "by_role": {
                role: {"users": count, "outgoing_attempts": outgoing_by_role[role],
                       "avg_daily_outgoing": outgoing_by_role[role] / (count * cfg["days"]),
                       "daily_cap": outgoing_limit(cfg, role),
                       "observed_max_daily_outgoing": daily_max_by_role[role]}
                for role, count in user_mix["role"].items()
            },
        },
        "local_hour_histogram": dict(sorted(Counter(t.hour for t in local_times).items())),
        "weekend_call_share": sum(t.weekday() >= 5 for t in local_times) / len(sessions),
        "category_counts": dict(Counter(c["category"] for c in context)),
        "pattern_counts": dict(Counter(c["pattern"] for c in context)),
        "outcome_counts": dict(Counter(r["call_outcome"] for r in sessions)),
        "distribution_diagnostics": comparisons, "graph": graph, "graph_review": graph_review,
        "notes": ["Category comparison covers initial selections before history overrides.",
                  "Relationship comparison covers newly sampled links. Historical links inherit the parent relationship.",
                  "Caller activity comparison covers newly sampled callers. Return and retry callers come from history.",
                  "Roster activity comparison covers all assigned activity levels.",
                  "Distribution flags are descriptive diagnostics, not independent significance tests.",
                  "Network metrics describe a synthetic graph. No empirical ground truth is claimed."],
    }
    if "hierarchy" in cfg or "queue" in cfg:
        diagnostics["reporting_relations"] = dict(Counter(c["reporting_relation"] for c in context))
    if "early_media" in cfg:
        diagnostics["early_media_counts_by_outcome"] = dict(Counter(
            row["call_outcome"] for row, detail in zip(sessions, context, strict=True)
            if detail["early_media_duration_ms"]
        ))
    if "queue" in cfg:
        inbound = [c for c in context if c["queue_status"]]
        served = [c for c in inbound if c["queue_status"] == "served"]
        rows_by_id = {row["session_id"]: row for row in sessions}
        waits = sorted(c["queue_wait_ms"] for c in inbound)
        goal = cfg["queue"]["service_target_seconds"]
        diagnostics["queue"] = {
            "offered": len(inbound), "served": len(served), "abandoned": len(inbound) - len(served),
            "redials": sum(bool(c["parent_session_id"]) for c in inbound),
            "target_seconds": goal,
            "served_within_target_share_of_offered": (
                sum(c["queue_wait_ms"] + rows_by_id[c["session_id"]]["ring_duration_ms"] <= goal * 1000
                    for c in served) / len(inbound) if inbound else None
            ),
            "median_wait_ms": median(waits) if waits else None,
        }
    return diagnostics


def queue_ledger(sessions, context, offered):
    """Retain offered arrivals and primary identities, retries, waits, answers and releases before overlay."""
    return tuple(offered), tuple((r.copy(), c.copy()) for r, c in zip(sessions, context, strict=True))


def overlap_ms(people, speech=None, seed=None):
    """For a reference, draw an independent renewal process from the configured ranges."""
    changes = Counter()
    for p in people:
        if speech is None:
            for t in p["talk_spurts"]:
                changes[time_ms(t["start_time"])] += 1
                changes[time_ms(t["end_time"])] -= 1
            continue
        rng = conference_rng(seed, p["session_id"], p["user_id"], "validation/speech")
        for span in p["attendance_intervals"]:
            stop = time_ms(span["left_at"])
            start = time_ms(span["joined_at"]) + rng.randint(0, speech["silence_ms_range"][1])
            while start < stop:
                finish = min(stop, start + rng.randint(*speech["talk_ms_range"]))
                changes[start] += 1
                changes[finish] -= 1
                start = finish + rng.randint(*speech["silence_ms_range"])
    previous = occupied = total = 0
    for stamp, change in sorted(changes.items()):
        if occupied >= 2:
            total += stamp - previous
        previous, occupied = stamp, occupied + change
    return total


def validate_session_media(cfg, model, settings, users, row, detail, session, people, streams, calendar):
    sid = row["session_id"]
    support = session["session_kind"] == "support_barge_in"
    mcu = session["mcu_start_time"]
    early = detail.get("early_media_duration_ms", 0)
    connected = row["media_duration_ms"] - early
    end = time_ms(row["end_time"])
    answer = end - connected
    if (session["early_media_duration_ms"] != early or session["connected_duration_ms"] != connected
            or (time_ms(session["answer_time"]) if session["answer_time"] else end) != answer):
        raise ValueError(f"Incorrect answer or connected duration for {sid}")
    humans = [p for p in people if p["endpoint_kind"] == "human"]
    by_user = {p["user_id"]: p for p in humans}
    caller, callee = (by_user[row[k]] for k in ("caller_id", "callee_id"))
    extra = [p for p in humans if p not in (caller, callee)]
    occupied = Counter()
    expected = Counter()
    def segment(path, src, dst, start, stop, phase="connected"):
        if start < stop:
            expected[path, src, dst, start, stop, phase] += 1

    a, b = caller["participant_id"], callee["participant_id"]
    if early:
        start = time_ms(row["start_time"]) if detail.get("queue_status") else answer - row["ring_duration_ms"]
        segment("direct", b, a, start, start + early, "early")
    switch = time_ms(mcu) if mcu else end
    segment("direct", a, b, answer, switch)
    segment("direct", b, a, answer, switch)
    if (bool(extra) != bool(mcu) or any(not p["attendance_intervals"] for p in extra)
            or (extra and min(p["attendance_intervals"][0]["joined_at"] for p in extra) != mcu)):
        raise ValueError(f"Invalid MCU transition for {sid}")
    allowed = settings["support"]["supervisor_roles"]
    if support and (detail.get("queue_status") != "served" or len(extra) != 1 or switch <= answer
                    or extra[0]["user_id"] not in supervisor_candidates(users, callee["user_id"], allowed)):
        raise ValueError(f"Invalid supervisor escalation for {sid}")
    bridge = next((p["participant_id"] for p in people if p["endpoint_kind"] == "MCU_BRIDGE"), None)
    if any(not (p["can_send"] and p["can_receive"]) for p in people if p["endpoint_kind"] == "MCU_BRIDGE"):
        raise ValueError(f"Invalid MCU bridge permissions for {sid}")
    primary_roles = ("caller", "callee") if not mcu else (("customer", "agent") if support else ("host", "invitee"))
    if (caller["session_role"], callee["session_role"]) != primary_roles:
        raise ValueError(f"Invalid primary roles for {sid}")
    for p in humans:
        uid, pid = p["user_id"], p["participant_id"]
        intervals = p["attendance_intervals"]
        if not p["can_send"] or not p["can_receive"]:
            raise ValueError(f"Invalid two-way permissions for {pid}")
        if p in extra:
            if (p["session_role"] != ("supervisor" if support else "invitee") or users[uid]["user_type"] != "internal"
                    or not 1 <= len(intervals) <= (1 if support else 2)):
                raise ValueError(f"Invalid additional attendee for {pid}")
        elif intervals != ([dict(interval_index=0, joined_at=session["answer_time"], left_at=session["end_time"])]
                           if connected else []):
            raise ValueError(f"Primary attendance differs from schedule for {pid}")
        for i, span in enumerate(intervals):
            start, stop = time_ms(span["joined_at"]), time_ms(span["left_at"])
            occupied[start] += 1
            occupied[stop] -= 1
            if p in extra:
                left, right = datetime.fromisoformat(span["joined_at"]), datetime.fromisoformat(span["left_at"])
                if (stop-start < settings["min_attendance_ms"] or (i and intervals[i-1]["left_at"] >= span["joined_at"])
                        or not on_shift(users[uid], left, right, clock_zone(cfg["timezone"]))):
                    raise ValueError(f"Invalid attendance or rejoin for {pid}")
                calendar.reserve(uid, left, right)
            if mcu:
                segment("mcu_uplink", pid, bridge, max(start, switch), stop)
                segment("mcu_downlink", bridge, pid, max(start, switch), stop)
        speech = settings["speech"]
        talk_lo, talk_hi = speech["talk_ms_range"]
        quiet_lo, quiet_hi = speech["silence_ms_range"]
        by_interval = defaultdict(list)
        for spurt in p["talk_spurts"]:
            by_interval[spurt["interval_index"]].append(spurt)
        for i, span in enumerate(intervals):
            previous, stop = time_ms(span["joined_at"]), time_ms(span["left_at"])
            for number, spurt in enumerate(by_interval[i]):
                left, right = time_ms(spurt["start_time"]), time_ms(spurt["end_time"])
                if (not (quiet_lo if number else 0) <= left-previous <= quiet_hi
                        or right-left > talk_hi or (right != stop and right-left < talk_lo)):
                    raise ValueError(f"Talk or silence outside configured bounds for {pid}")
                previous = right
            if stop-previous > quiet_hi:
                raise ValueError(f"Missing talk spurts for {pid}")
    peak = max(accumulate(occupied[t] for t in sorted(occupied)), default=0)
    if (session["peak_concurrent_humans"] != peak
            or session["human_participant_count"] != sum(bool(p["attendance_intervals"]) for p in humans)):
        raise ValueError(f"Invalid human attendance counts for {sid}")
    observed = Counter()
    participants = {p["participant_id"]: p for p in people}
    networks = settings["media"]["network_profile_by_role"]
    overrides = settings["media"]["codec_weights_by_role"]
    seen_ssrc = set()
    for r in streams:
        path, src, dst = (r[k] for k in ("path_kind", "sender_participant_id", "receiver_participant_id"))
        start, stop = time_ms(r["start_time"]), time_ms(r["end_time"])
        observed[path, src, dst, start, stop, r["phase"]] += 1
        codec = r["codec"]
        fmt = model["rtp_formats"].get(codec)
        if (not fmt or model["codec_packet_ms"][codec] != r["ptime_ms"] or fmt["clock_hz"] != r["clock_hz"]
                or fmt["payload_type"] != r["payload_type"] or r["media_protocol"] != row["media_protocol"]
                or r["ssrc"] in seen_ssrc or r["sent_packet_count"] != (stop-start)//r["ptime_ms"]):
            raise ValueError(f"Invalid codec, SSRC or packet count for {r['stream_id']}")
        seen_ssrc.add(r["ssrc"])
        if r["estimated_mos"] is not None or r["mos_model_id"] is not None:
            raise ValueError(f"No MOS model configured for {r['stream_id']}")
        network = "default"
        if path == "direct":
            compatible = codec == row["codec"]
        else:
            direction = path.removeprefix("mcu_")
            role = users[participants[src if direction == "uplink" else dst]["user_id"]]["role"]
            network = networks.get(role, {}).get(direction, "default")
            options = media_options(cfg, model, model["categories"][detail["category"]], row["signaling_protocol"])
            compatible = codec in options.get(r["media_protocol"], {}) and (role not in overrides or overrides[role].get(codec, 0))
        if not compatible or network != r["network_profile_id"]:
            raise ValueError(f"Incompatible codec or network profile for {r['stream_id']}")
        if (r["received_packet_count"] is not None
                and r["received_packet_count"] + r["network_lost_packet_count"] != r["sent_packet_count"]):
            raise ValueError(f"Delivery packet count mismatch for {r['stream_id']}")
    if expected != observed or session["sent_packet_count"] != sum(r["sent_packet_count"] for r in streams):
        raise ValueError(f"Media coverage or packet total differs from attendance for {sid}")


def check_attendance_decision(cfg, settings, users, session, decision, calendar):
    """Reconcile proposal timings and rejection reasons against the pre-admission calendar."""
    support = "queue" in cfg
    selected, requested = decision["selected"], decision["requested_humans"]
    rules = settings["support" if support else "enterprise"]
    plans = decision["candidates"]
    if support:
        order = supervisor_candidates(users, session["callee_id"], rules["supervisor_roles"])
        bounds = (3, 3)
    else:
        order = enterprise_invitees(users, session, rules["invitee_weights"], cfg["seed"]) if selected else []
        bounds = rules["human_count_range"]
    if ((selected and (type(requested) is not int or not bounds[0] <= requested <= bounds[1]))
            or (not selected and requested is not None)
            or [p["user_id"] for p in plans] != order[:len(plans)]):
        raise ValueError("Invalid conference request size or candidate order")
    answer, end = time_ms(session["answer_time"]), time_ms(session["end_time"])
    minimum = settings["min_attendance_ms"]
    accepted = 0
    finished = False
    for p in plans:
        if finished:
            raise ValueError("Extra conference candidate after admission target")
        delay, offset, gap = (p[k] for k in ("join_delay_ms", "leave_before_end_ms", "rejoin_gap_ms"))
        if support:
            timing = ((True, delay, rules["join_after_answer_ms_range"]), (False, offset, (0, 0)), (False, gap, (0, 0)))
        else:
            timing = ((p["late_join"], delay, rules["late_join_delay_ms_range"]),
                      (p["early_leave"], offset, rules["leave_before_end_ms_range"]),
                      (p["rejoin"], gap, rules["rejoin_gap_ms_range"]))
        if any(not (low <= value <= high if drawn else value == 0) for drawn, value, (low, high) in timing):
            raise ValueError("Invalid planned attendance timing")
        first, last = answer + delay, end - offset
        spans = [(datetime.fromisoformat(s["joined_at"]), datetime.fromisoformat(s["left_at"])) for s in p["intervals"]]
        possible = last-first >= (2*minimum + gap if gap else minimum) and (not support or delay > 0)
        if possible != bool(spans):
            raise ValueError("Invalid attendance feasibility decision")
        if not spans:
            expected = "insufficient_time"
        else:
            if (time_ms(p["intervals"][0]["joined_at"]) != first or time_ms(p["intervals"][-1]["left_at"]) != last
                    or len(spans) != 1 + bool(gap) or any(b-a < timedelta(milliseconds=minimum) for a,b in spans)
                    or (gap and spans[1][0]-spans[0][1] != timedelta(milliseconds=gap))):
                raise ValueError("Proposed attendance differs from candidate timings")
            uid = p["user_id"]
            if not all(on_shift(users[uid], a, b, clock_zone(cfg["timezone"])) for a,b in spans):
                expected = "off_shift"
            elif not all(calendar.fits(uid, a, b) for a,b in spans):
                expected = "line_busy"
            else:
                expected = "admitted" if selected else "available"
        if p["status"] != expected:
            raise ValueError("Candidate rejection differs from primary/overlay line occupancy")
        accepted += expected == "admitted"
        finished = expected == "available" or (selected and accepted == requested-2)
    if not finished and len(plans) != len(order):
        raise ValueError("Incomplete conference candidate search")
    reason = "not_selected"
    if selected:
        reason = "admitted" if accepted else "no_available_candidate"
        if plans and all(p["status"] == "insufficient_time" for p in plans):
            reason = "insufficient_time"
    if decision["decision"] != reason:
        raise ValueError("Incorrect conference decision outcome")


def supervisor_delay_reference(cfg, settings, users, session, calendar):
    """Conditional mean and variance for this opportunity before reserving its supervisor."""
    rules = settings["support"]
    low, high = rules["join_after_answer_ms_range"]
    low = max(1, low)
    last = min(high, session["connected_duration_ms"] - settings["min_attendance_ms"])
    answer, end = (datetime.fromisoformat(session[k]) for k in ("answer_time", "end_time"))
    zone = clock_zone(cfg["timezone"])
    remaining = 1.0
    components = []
    for uid in supervisor_candidates(users, session["callee_id"], rules["supervisor_roles"]):
        # All stays end at call end. Moving the join later can only remove a
        # staffing or capacity conflict, so feasible integer delays form a suffix.
        left, right = low, last + 1
        while left < right:
            mid = (left + right) // 2
            start = answer + timedelta(milliseconds=mid)
            if on_shift(users[uid], start, end, zone) and calendar.fits(uid, start, end):
                right = mid
            else:
                left = mid + 1
        width = last - left + 1
        if width > 0:
            chance = width / (high - low + 1)
            components.append((remaining * chance, (left + last) / 2, (width**2 - 1) / 12))
            remaining *= 1 - chance
            if not remaining:
                break
    mass = sum(weight for weight, _, _ in components)
    if not mass:
        raise ValueError("Admitted supervisor has no feasible configured join delay")
    mean = sum(w*m for w, m, _ in components) / mass
    variance = sum(w*(v + (m-mean)**2) for w, m, v in components) / mass
    return mean, variance


def conference_checks(cfg, model, settings, users, sessions, context, offered, primary, tables, *, traced=False):
    validate_sidecars(tables, sessions, list(users.values()), settings["media"]["network_profiles"], traced)
    if primary != queue_ledger(sessions, context, offered):
        raise ValueError("conference.queue_parity: primary schedule changed")
    size = sum(bool(c.get("queue_status")) for c in context)
    metrics = {"conference.primary_schedule_parity": criterion(1, 1, (1, 1), "exact match",
               "all primary attempts", "primary schedule including offered arrivals", len(sessions), 1),
               "conference.queue_parity": criterion(1 if size else None, 1, (1, 1), "exact match",
               "queue offers", "served and abandoned attempts", size, 1)}
    if not size:
        metrics["conference.queue_parity"]["status"] = "inapplicable"
    calendar = primary_calendar(cfg, sessions, context)
    people, streams = defaultdict(list), defaultdict(list)
    for p in tables["participants"]:
        people[p["session_id"]].append(p)
    for r in tables["media_streams"]:
        streams[r["session_id"]].append(r)
    attempts = {r["session_id"]: (r, c) for r, c in zip(sessions, context, strict=True)}
    decisions = {d["session_id"]: d for d in tables["conference_decisions"]}
    support = "queue" in cfg
    family = "support" if support else "enterprise"
    rules = settings[family]
    eligible = {sid for sid, (row, c) in attempts.items() if row["call_outcome"] == "answered" and
                (c.get("queue_status") == "served" if support else c["category"] in rules["eligible_categories"])}
    if eligible != decisions.keys():
        raise ValueError("Incomplete eligible conference decisions")
    observed_overlap, reference_overlap = [], []
    delay_reference = []
    for s in sorted(tables["sessions_v2"], key=lambda s: (s["answer_time"] or "", s["session_id"])):
        sid = s["session_id"]
        row, detail = attempts[sid]
        d = decisions.get(sid)
        if d:
            check_attendance_decision(cfg, settings, users, s, d, calendar)
            admitted = {p["user_id"]: p["intervals"] for p in d["candidates"] if p["status"] == "admitted"}
            actual = {p["user_id"]: p["attendance_intervals"] for p in people[sid]
                      if p["user_id"] not in (None, row["caller_id"], row["callee_id"])}
            if admitted != actual or bool(actual) != (d["decision"] == "admitted") or (not d["selected"] and actual):
                raise ValueError(f"Decision/attendance mismatch for {sid}")
        if s["session_kind"] == "support_barge_in":
            delay_reference.append(supervisor_delay_reference(cfg, settings, users, s, calendar))
        validate_session_media(cfg, model, settings, users, row, detail, s, people[sid], streams[sid], calendar)
        if s["mcu_start_time"]:
            if not d or not d["selected"] or s["session_kind"] != ("support_barge_in" if support else "enterprise_meeting"):
                raise ValueError(f"Ineligible conference for {sid}")
            humans = [p for p in people[sid] if p["user_id"]]
            observed_overlap.append(overlap_ms(humans) / s["connected_duration_ms"])
            reference_overlap.append(overlap_ms(humans, settings["speech"], cfg["seed"]) / s["connected_duration_ms"])

    def share(key, events, target, denominator):
        n = len(events)
        margin = 4 * math.sqrt(target * (1-target) / max(n, 1))
        metrics["conference." + key] = criterion(fmean(events) if n else None, target,
            (max(0, target-margin), min(1, target+margin)), "share", denominator, family, n, 30)
    decisions = list(decisions.values())
    selected = [d for d in decisions if d["selected"]]
    probability = rules["selection_probability"]
    share(family + ".selection", [d["selected"] for d in decisions], probability, "eligible answered attempts")
    if support:
        feasible = sum(any(c["status"] in ("available", "admitted") for c in d["candidates"]) for d in decisions)
        share("support.realized_barge_in", [d["decision"] == "admitted" for d in decisions],
              probability * feasible / max(1, len(decisions)), "all served offers, adjusted for supervisor availability")
        delays = [time_ms(s["mcu_start_time"]) - time_ms(s["answer_time"]) for s in tables["sessions_v2"]
                  if s["session_kind"] == "support_barge_in"]
        low, high = rules["join_after_answer_ms_range"]
        if any(not low <= delay <= high for delay in delays):
            raise ValueError("Supervisor join delay outside configured range")
        expected = fmean(m for m, _ in delay_reference) if delays else None
        margin = 4 * math.sqrt(sum(v for _, v in delay_reference)) / len(delays) if delays else 0
        metrics["conference.support.join_delay"] = criterion(fmean(delays) if delays else None, expected,
            (max(low, expected-margin), min(high, expected+margin)) if delays else (low, high),
            "ms", "admitted supervisors", "available post-answer opportunities", len(delays), 30)
    else:
        low, high = rules["human_count_range"]
        width = max(1, (high-low+100)//100)
        for first in range(low, high+1, width):
            last = min(high, first+width-1)
            label = str(first) if first == last else f"{first}-{last}"
            share(f"enterprise.requested_size.{label}", [first <= d["requested_humans"] <= last for d in selected],
                  (last-first+1)/(high-low+1), "selected attempts")
        candidates = [c for d in selected for c in d["candidates"]]
        by_sid = {s["session_id"]: s for s in tables["sessions_v2"]}
        realized = defaultdict(list)
        proposed = defaultdict(list)
        for d in selected:
            sid = d["session_id"]
            attendees = {p["user_id"]: p for p in people[sid]}
            for c in d["candidates"]:
                if c["status"] != "admitted":
                    continue
                spans = attendees[c["user_id"]]["attendance_intervals"]
                realized["late_join"].append(spans[0]["joined_at"] > by_sid[sid]["answer_time"])
                realized["early_leave"].append(spans[-1]["left_at"] < by_sid[sid]["end_time"])
                realized["rejoin"].append(len(spans) == 2)
                proposed["late_join"].append(c["join_delay_ms"] > 0)
                proposed["early_leave"].append(c["leave_before_end_ms"] > 0)
                proposed["rejoin"].append(c["rejoin_gap_ms"] > 0)
        for key in ("late_join", "early_leave", "rejoin"):
            share("enterprise." + key, [c[key] for c in candidates], rules[key + "_probability"],
                  "candidate timing proposals before capacity and duration filtering")
            expected = fmean(proposed[key]) if proposed[key] else None
            metrics["conference.enterprise.realized_" + key] = criterion(
                fmean(realized[key]) if realized[key] else None, expected, (expected, expected),
                "share", "admitted additional humans", "actual attendance against admitted proposals", len(realized[key]), 1)
    n = len(observed_overlap)
    ref = fmean(reference_overlap) if n else None
    residuals = [a-b for a,b in zip(observed_overlap, reference_overlap)]
    margin = 4 * stdev(residuals)/math.sqrt(n) if n > 1 else 1
    metrics["conference.speech_overlap"] = criterion(fmean(observed_overlap) if n else None, ref,
        (max(0, ref-margin), min(1, ref+margin)) if n else (0, 1), "share of connected time",
        "mean per admitted session", "at least two simultaneous human talkers", n, 30)
    enforce_criteria(metrics)
    return metrics


def conference_trace_checks(path, cfg, settings, tables, run_id):
    """Read staged packets sequentially; retain only one receiver's arrivals at a time."""
    pending = {r["stream_id"]: r for r in tables["media_streams"]}
    speech = SpeechSources(tables["participants"])
    strata = defaultdict(lambda: dict(sent=0, lost=0, expected=0., variance=0., jitter=[], reference=[]))
    with path.open(encoding="utf-8") as file:
        for stream_id, events in groupby(map(json.loads, file), lambda e: e.get("stream_id")):
            leg = pending.pop(stream_id, None)
            if leg is None:
                raise ValueError(f"Unexpected or repeated trace stream {stream_id}")
            hz, ptime = leg["clock_hz"], leg["ptime_ms"]
            begin = time_ms(leg["start_time"])
            network = settings["media"]["network_profiles"][leg["network_profile_id"]]
            delay_min, delay_max = transit_bounds(network)
            cohort = strata[leg["path_kind"], leg["network_profile_id"]]
            rng = conference_rng(cfg["seed"], leg["session_id"], stream_id, "validation/jitter")
            enter = network["burst_start_probability"]
            persistence = 1 - enter - network["burst_end_probability"]
            probability = covariance = 0.
            arrivals, reference = [], []
            seen = 0
            first_seq = next_seq = next_ts = summary = None
            for event in events:
                if (event.get("schema_version") != 2 or event.get("session_id") != leg["session_id"]
                        or event.get("run_id") != run_id or event.get("ssrc") != leg["ssrc"]
                        or event.get("clock_hz") != hz or summary is not None):
                    raise ValueError(f"Invalid v2 trace identity or ordering for {stream_id}")
                if event["kind"] == "receiver_summary":
                    summary = event
                    continue
                seq, ts = event.get("sequence"), event.get("timestamp")
                if (type(ts) is not int or not 0 <= ts < 2**32 or (next_ts is not None and next_ts != ts)
                        or type(seq) is not int or not 0 <= seq < 65536 or (next_seq is not None and next_seq != seq)):
                    raise ValueError(f"Invalid RTP timestamp or sequence progression for {stream_id}")
                next_seq, next_ts = (seq+1) % 65536, (ts+hz*ptime//1000) % 2**32
                if first_seq is None:
                    first_seq = seq
                stamp = begin + seen * ptime
                if (seen >= leg["sent_packet_count"] or event.get("kind") != "rtp" or event["send_ms"] != stamp
                        or event.get("payload_type") != leg["payload_type"]
                        or ("talker_basis" in event and event["talker_basis"] != "scheduled_source_activity")
                        or event.get("talker_participant_ids") != speech.at(leg, stamp)):
                    raise ValueError(f"Invalid packet timing, payload or mix for {stream_id}")
                arrival = event["arrival_ms"]
                if (event["lost"] is not (arrival is None) or
                        (arrival is not None and (type(arrival) is not int or arrival < stamp))):
                    raise ValueError(f"Invalid packet delivery for {stream_id}")
                if arrival is not None and not delay_min <= arrival-stamp <= delay_max:
                    raise ValueError(f"Transit delay outside configured range for {stream_id}")
                is_late = arrival is not None and arrival - stamp > network["playout_delay_ms"]
                if event["late_discard"] is not is_late:
                    raise ValueError(f"Invalid late discard for {stream_id}")
                if arrival is not None:
                    arrivals.append((arrival, seen, arrival - stamp))
                    amplitude = network["jitter_ms"]
                    delay = max(0, round(network["delay_ms"] + rng.uniform(-amplitude, amplitude)))
                    reference.append((stamp+delay, seen, delay))
                probability = enter + persistence * probability
                variance = probability * (1-probability)
                covariance *= persistence
                cohort["expected"] += probability
                cohort["variance"] += variance + 2*covariance
                covariance += variance
                seen += 1
            received = len(arrivals)
            lost = seen - received
            receiver = verify_receiver_summary(stream_id, summary, arrivals, first_seq, seen, hz, network["playout_delay_ms"])
            ticks = receiver["rtcp_jitter_ticks"]
            jitter = ticks * 1000 / hz if received else None
            if (seen != leg["sent_packet_count"] or received != leg["received_packet_count"]
                    or lost != leg["network_lost_packet_count"] or receiver["late_discarded"] != leg["late_discard_count"]
                    or receiver["reordered"] != leg["reordered_packet_count"] or ticks != leg["receiver_jitter_ticks"]
                    or jitter != leg["receiver_jitter_ms"]):
                raise ValueError(f"Receiver summary or packet count mismatch for {stream_id}")
            cohort["sent"] += seen
            cohort["lost"] += lost
            if received:
                cohort["jitter"].append(jitter)
                cohort["reference"].append(receiver_jitter(reference, hz) * 1000 / hz)
    if pending:
        raise ValueError("Missing v2 trace streams")
    metrics = {}
    for (kind, profile), group in strata.items():
        prefix = f"conference.qos.{kind}.{profile}"
        sent, size = group["sent"], len(group["jitter"])
        expected = group["expected"] / sent if sent else 0
        margin = 4 * math.sqrt(max(0, group["variance"])) / max(1, sent)
        metrics[prefix+".packet_loss"] = criterion(group["lost"]/sent if sent else None, expected,
            (max(0, expected-margin), min(1, expected+margin)), "share", "transmitted packets", prefix,
            sent, 1 if group["variance"] == 0 else 30)
        reference = fmean(group["reference"]) if size else None
        residuals = [v-r for v,r in zip(group["jitter"], group["reference"])]
        margin = 4 * stdev(residuals)/math.sqrt(size) if size > 1 else 0
        metrics[prefix+".receiver_jitter"] = criterion(fmean(group["jitter"]) if size else None, reference,
            (max(0, reference-margin), reference+margin) if size else (None, None),
            "ms", "streams with received packets", prefix, size,
            5 if settings["media"]["network_profiles"][profile]["jitter_ms"] else 1)
    enforce_criteria(metrics)
    return metrics
