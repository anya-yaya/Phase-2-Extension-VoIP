from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from statistics import fmean, median, pstdev, stdev
import ipaddress
import math
import json
import random
from itertools import accumulate, groupby
from .domain import FIELDS, iso_utc
from .config import (
    GRAPH_REVIEW_GROUPS, GRAPH_REVIEW_METRICS, RETRY_OUTCOMES, clock_zone,
    category_hours, combine, configured_hours, duration_quantile, outgoing_limit, session_target,
)
from .population import reporting_relation
from .scheduler import LineCalendar, SupportQueue
from .trace import DEFAULT_NETWORK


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


def trace_checks(path, cfg, model, sessions, context, run_id):
    network = DEFAULT_NETWORK | cfg.get("trace_network", {})
    amplitude = network["jitter_ms"]
    start = network["burst_start_probability"]
    persistence = 1 - start - network["burst_end_probability"]
    pending = {}
    for row, detail in zip(sessions, context, strict=True):
        if row["packet_count"]:
            hz = model["rtp_formats"][row["codec"]]["clock_hz"]
            early = detail.get("early_media_packet_count", 0)
            connected = (row["packet_count"] - early) // 2
            for phase, direction, count in (("early", "callee_to_caller", early),
                                            ("connected", "caller_to_callee", connected),
                                            ("connected", "callee_to_caller", connected)):
                if count:
                    pending[row["session_id"], phase, direction] = (count, hz, model["codec_packet_ms"][row["codec"]])
    lost = sent = 0
    expected_loss = variance = 0.
    jitter_values, jitter_reference = [], []
    with path.open(encoding="utf-8") as source:
        events = (json.loads(line) for line in source)
        for key, stream in groupby(events, lambda e: (e["session_id"], e["phase"], e["direction"])):
            if key not in pending:
                raise ValueError(f"Unexpected trace stream {key}")
            count, hz, ptime = pending.pop(key)
            tick_step = hz * ptime // 1000
            next_timestamp = next_send = None
            rng = random.Random(f"jitter-reference:{key}")
            arrivals, reference = [], []
            seen = 0
            summary = None
            probability = covariance = 0.
            for event in stream:
                if event["run_id"] != run_id or summary is not None:
                    raise ValueError(f"Invalid trace ordering or run for {key}")
                if event["kind"] == "receiver_summary":
                    summary = event
                    continue
                if event["kind"] != "rtp" or event["clock_hz"] != hz:
                    raise ValueError(f"Invalid RTP event for {key}")
                stamp, arrival = event["send_ms"], event["arrival_ms"]
                timestamp = event.get("timestamp")
                if (type(timestamp) is not int or not 0 <= timestamp < 2**32
                        or (next_timestamp is not None and timestamp != next_timestamp)):
                    raise ValueError(f"Invalid RTP timestamp progression for {key} at packet {seen}")
                if next_send is not None and stamp != next_send:
                    raise ValueError(f"Invalid RTP send interval for {key} at packet {seen}")
                next_timestamp = (timestamp + tick_step) % 2**32
                next_send = stamp + ptime
                if event["lost"] != (arrival is None):
                    raise ValueError(f"Inconsistent packet loss for {key}")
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
            ticks = receiver_jitter(arrivals, hz)
            dropped = seen - len(arrivals)
            if (seen != count or summary is None or summary.get("clock_hz", hz) != hz or summary["sent"] != seen
                    or summary["received"] != len(arrivals) or summary["network_lost"] != dropped
                    or summary["rtcp_jitter_ticks"] != ticks):
                raise ValueError(f"Receiver summary or packet count mismatch for {key}")
            sent += seen
            lost += dropped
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
