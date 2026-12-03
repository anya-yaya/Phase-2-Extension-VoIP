from collections import Counter
from datetime import date, datetime, time, timedelta
from statistics import median
import ipaddress
import math
from .domain import FIELDS, iso_utc
from .config import (
    GRAPH_REVIEW_GROUPS, GRAPH_REVIEW_METRICS, RETRY_OUTCOMES, clock_zone,
    outgoing_limit, session_target,
)
from .population import reporting_relation
from .scheduler import LineCalendar, SupportQueue


def validate(cfg, model, users, sessions, context):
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
        seen[uid] = row
        pair_counts[pair] += 1
        key = (begin.astimezone(zone).date(), a)
        counts[key] += 1
        if counts[key] > outgoing_limit(cfg, users[a]["role"]):
            raise ValueError(f"Daily outgoing limit exceeded for {a}")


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
