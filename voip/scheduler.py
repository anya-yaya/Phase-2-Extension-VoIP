from collections import Counter, defaultdict, deque
from heapq import merge
from datetime import date, datetime, time, timedelta
import math
import random
from .domain import RoutingDecision, direct_sidecars, iso_utc
from .config import RETRY_OUTCOMES, choose, clock_zone, combine, outgoing_limit, session_target
from .population import (active, conference_rng, enterprise_invitees, hierarchy_weight, relationship_pools,
                         reporting_relation, supervisor_candidates)
from .session import build_session, conference_media


def category_open(cfg, model, category, hour):
    if category == "support" and "queue" in cfg:
        return cfg["queue"]["staffing"].get(str(hour), 0) > 0
    early, late = model["categories"][category]["hours"]
    return early <= hour < late


def traffic_weight(cfg, stamp):
    if "hour_weights" in cfg:
        return cfg["hour_weights"].get(str(stamp.hour), 0) * cfg["day_weights"][stamp.weekday()]
    return ((1 if stamp.hour in cfg["peak_hours"] else cfg["off_peak_weight"])
            * (1 if stamp.weekday() < 5 else cfg["weekend_weight"]))


class LineCalendar:
    """Each endpoint has a bounded number of independently reservable lines."""

    def __init__(self, capacity):
        self.capacity = capacity
        self.intervals = defaultdict(list)

    def ready(self, uid, stamp):
        reservations = self.intervals.get(uid, ())
        occupied = sum(start <= stamp < end for start, end in reservations)
        if occupied < self.capacity:
            return stamp
        changes = Counter()
        for start, end in reservations:
            if start > stamp:
                changes[start] += 1
            if end > stamp:
                changes[end] -= 1
        for stamp in sorted(changes):
            occupied += changes[stamp]
            if occupied < self.capacity:
                return stamp

    def fits(self, uid, start, end):
        changes = Counter()
        for reserved_start, reserved_end in self.intervals.get(uid, ()):
            if reserved_start < end and start < reserved_end:
                changes[max(start, reserved_start)] += 1
                changes[min(end, reserved_end)] -= 1
        occupied = 0
        for stamp in sorted(changes):
            occupied += changes[stamp]
            if occupied >= self.capacity:
                return False
        return True

    def reserve(self, uid, start, end):
        if not self.fits(uid, start, end):
            raise ValueError(f"Endpoint capacity exceeded for {uid}")
        self.intervals[uid].append((start, end))


class SupportQueue:
    """Dispatch inbound customers to a bounded roster with patience and wrap-up."""

    def __init__(self, cfg, users, rng):
        self.rules = cfg["queue"]
        self.agents = [u for u in users.values() if u["role"] == "support_agent"]
        self.rng = rng
        self.free_at = {}
        self.customer_free_at = {}
        self.abandoned = {}

    def customers_at(self, stamp, users):
        return [u for u in users if u["role"] == "customer"
                and self.customer_free_at.get(u["user_id"], stamp) <= stamp]

    def staff_at(self, stamp):
        count = self.rules["staffing"].get(str(stamp.hour), 0)
        staff = [agent for agent in self.agents if active(agent, stamp)]
        if not staff or not count:
            return []
        offset = stamp.date().toordinal() % len(staff)
        return (staff[offset:] + staff[:offset])[:count]

    def route(self, stamp, customers, calendar=None):
        if calendar is None:
            calendar = LineCalendar(1)
        window = timedelta(minutes=self.rules["redial_window_minutes"])
        retries = [u for u in customers if u["user_id"] in self.abandoned
                   and timedelta(0) < stamp - self.abandoned[u["user_id"]][0] <= window]
        parent = None
        if retries and self.rng.random() < self.rules["redial_probability"]:
            caller = self.rng.choice(retries)
            _, parent = self.abandoned[caller["user_id"]]
        else:
            caller = self.rng.choice(customers)
        patience = self.rng.lognormvariate(math.log(self.rules["patience_median_seconds"]),
                                           self.rules["patience_sigma"])
        patience_ms = max(1000, round(patience * 1000))
        deadline = stamp + timedelta(milliseconds=patience_ms)
        cursor = stamp
        callee = self.staff_at(stamp)[0]
        wait_ms = patience_ms
        while cursor < deadline:
            boundary = cursor.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            staff = self.staff_at(cursor)
            if staff:
                def ready_at(agent):
                    uid = agent["user_id"]
                    return max(calendar.ready(uid, cursor), self.free_at.get(uid, cursor))
                candidate = min(staff, key=ready_at)
                ready = ready_at(candidate)
                if ready < min(deadline, boundary):
                    callee = candidate
                    wait_ms = round((ready - stamp).total_seconds() * 1000)
                    break
            cursor = boundary
        if wait_ms >= patience_ms:
            service = {"outcome": "canceled", "status": "abandoned", "wait_ms": patience_ms, "ring_ms": 0}
        else:
            service = {"outcome": "answered", "status": "served", "wait_ms": wait_ms,
                       "ring_ms": self.rng.randint(600, 1700)}
        return caller, callee, service, parent

    def commit(self, session, service):
        end = datetime.fromisoformat(session["end_time"])
        self.abandoned.pop(session["caller_id"], None)
        self.customer_free_at[session["caller_id"]] = end
        if service["status"] == "served":
            self.free_at[session["callee_id"]] = end + timedelta(seconds=self.rules["wrap_up_seconds"])
        else:
            self.abandoned[session["caller_id"]] = (end, session["session_id"])


def slots(cfg, model, rng, capacity):
    first_day = date.fromisoformat(cfg["start_date"])
    zone = clock_zone(cfg["timezone"])
    hours = {}
    for day in range(cfg["days"]):
        local_day = first_day + timedelta(days=day)
        for hour in range(24):
            stamp = datetime.combine(local_day, time(hour), zone)
            category_mass = sum(weight for category, weight in cfg["categories"].items()
                                if category_open(cfg, model, category, hour))
            if category_mass:
                hours[stamp] = category_mass * traffic_weight(cfg, stamp)
    if not any(hours.values()):
        raise ValueError("No enabled hours in the observation window")
    timestamps = []
    for hour in rng.choices(list(hours), list(hours.values()), k=capacity):
        if "queue" in cfg:
            offset = rng.randrange(3300)
        elif hour.hour in cfg["burst_hours"] and rng.random() < .65:
            offset = rng.randrange(300, 660)
        elif hour.hour in cfg["periodic_hours"] and rng.random() < .65:
            offset = rng.choice((0, 900, 1800, 2700)) + rng.randrange(120)
        else:
            offset = rng.randrange(3300)
        timestamps.append(hour + timedelta(seconds=offset))
    return sorted(timestamps)


def candidate_slots(cfg, model, rng, target):
    """Visit spare arrivals only to replace rejected primary arrivals."""
    primary = slots(cfg, model, rng, target)
    spare = slots(cfg, model, rng, min(max(256, 4 * target), 100_000))
    return merge(((t, False) for t in primary), ((t, True) for t in spare))


def generate(cfg, model, users, rng, audit, streams=None, *, offered_starts=None):
    target = session_target(cfg)
    role_weights = cfg.get("outgoing_role_weights", {})
    limits = {uid: outgoing_limit(cfg, user["role"]) for uid, user in users.items()}
    capacity = cfg["days"] * sum(limits[uid] for uid, user in users.items()
                                 if user["active_in_observation"])
    if target > capacity:
        raise ValueError(f"Requested {target} sessions exceed the observation-active capacity of {capacity} "
                         "outgoing attempts under the daily caps")
    early_rng = random.Random(f"{cfg['seed']}:early_media") if "early_media" in cfg else None
    sessions, context = [], []
    history = deque(maxlen=40)
    used_parents = set()
    queue = SupportQueue(cfg, users, streams.queue if streams else rng) if "queue" in cfg else None
    pair_counts, daily_counts = Counter(), Counter()
    observation_start = datetime.combine(date.fromisoformat(cfg["start_date"]), time(), clock_zone(cfg["timezone"]))
    observation_end = observation_start + timedelta(days=cfg["days"])
    calendar = LineCalendar(cfg.get("line_capacity", 1))
    rejected = Counter()
    offered = 0
    for stamp, spare in candidate_slots(cfg, model, streams.arrivals if streams else rng, target):
        if spare and len(sessions) >= offered:
            continue
        offered += int(not spare)
        if not spare and offered_starts is not None:
            offered_starts.append(stamp)
        available = [u for u in users.values() if active(u, stamp)]
        on_call = len(available) < 2 and bool(cfg["categories"].get("emergency", 0))
        if on_call:
            available = [u for u in users.values() if u["active_in_observation"]]
        available = [u for u in available if calendar.ready(u["user_id"], stamp) <= stamp]
        eligible_callers = [u for u in available
                            if daily_counts[(stamp.date(), u["user_id"])] < limits[u["user_id"]]]
        eligible = {u["user_id"]: u for u in eligible_callers}
        available_ids = {u["user_id"] for u in available}
        if not eligible or (len(available) < 2 and not queue):
            rejected["endpoint capacity or daily cap"] += 1
            continue
        queue_customers = queue.customers_at(stamp, eligible_callers) if queue and queue.staff_at(stamp) else []
        category_weights = {}
        for key, weight in cfg["categories"].items():
            if ((len(available) >= 2 or (queue and key == "support"))
                    and (not on_call or key == "emergency")
                    and (not queue or key != "support" or queue_customers)
                    and category_open(cfg, model, key, stamp.hour)
                    and any(key in u["preferred_categories"] for u in eligible_callers)):
                category_weights[key] = weight
        if not any(category_weights.values()):
            rejected["category or staffing"] += 1
            continue
        category = choose(rng, category_weights, audit, "category")
        rule = model["categories"][category]
        parent = None
        service = None
        if queue and category == "support":
            caller, callee, service, parent = queue.route(stamp, queue_customers, calendar)
            relationship = "customer_support"
            pattern = "retry" if parent else ("burst" if stamp.hour in cfg["peak_hours"] else "routine")
        for previous, old_context, old_stamp in reversed(history if service is None else ()):
            if queue and old_context["category"] == "support":
                continue
            if old_context["parent_session_id"] or previous["session_id"] in used_parents:
                continue
            gap = (stamp - old_stamp).total_seconds()
            if not 0 < gap <= 3600 or not category_weights.get(old_context["category"], 0):
                continue
            if datetime.fromisoformat(previous["end_time"]) > stamp:
                continue
            a, b = previous["caller_id"], previous["callee_id"]
            if previous["call_outcome"] == "answered":
                if (b in eligible and a in available_ids
                        and old_context["category"] in users[b]["preferred_categories"]):
                    if rng.random() < cfg["return_probability"]:
                        caller, callee, pattern = users[b], users[a], "return"
                        parent = previous["session_id"]
                    if not parent:
                        break
            elif (previous["call_outcome"] in RETRY_OUTCOMES
                  and a in eligible and b in available_ids):
                if rng.random() < cfg["retry_probability"]:
                    caller, callee, pattern = users[a], users[b], "retry"
                    parent = previous["session_id"]
                if not parent:
                    break
            if parent:
                used_parents.add(parent)
                category = old_context["category"]
                rule = model["categories"][category]
                relationship = old_context["relationship"]
                break
        if not parent and service is None:
            caller_id = choose(rng, {
                u["user_id"]: model["activity"][u["activity_level"]] * role_weights.get(u["role"], 1)
                for u in eligible_callers if category in u["preferred_categories"]
            }, audit, "caller_activity", {u["user_id"]: u["activity_level"] for u in eligible_callers})
            caller = users[caller_id]
            candidates = [u for u in available if u["user_id"] != caller_id]
            pools = relationship_pools(caller, candidates)
            relationships = {name: weight for name, weight in cfg["relationships"].items()
                             if pools[name] and weight}
            if not relationships:
                rejected["relationship"] += 1
                continue
            relationship = choose(rng, relationships, audit, "relationship")
            callee_id = choose(rng, {
                u["user_id"]: cfg["repeat_pair_weight"] ** min(pair_counts[tuple(sorted((caller_id, u["user_id"])))], 5)
                * (2 if category in u["preferred_categories"] else 1)
                * hierarchy_weight(cfg, caller, u)
                for u in pools[relationship]
            })
            callee = users[callee_id]
            multipliers = dict(model["behavior"][caller["behavior_profile"]])
            for name in ("burst", "periodic"):
                favored = stamp.hour in cfg[f"{name}_hours"]
                multipliers[name] = multipliers.get(name, 1) * (4 if favored else .35)
            pattern = choose(rng, combine(rule["patterns"], multipliers))
        uid = f"VOIP-{len(sessions) + 1:06d}"
        decision = RoutingDecision(caller, callee, category, pattern, relationship, parent, service)
        session, early_ms, early_packets = build_session(
            uid, stamp, decision, cfg, model, streams.media if streams else rng, audit,
            early_rng, duration_rng=streams.duration if streams else rng)

        end = datetime.fromisoformat(session["end_time"])
        if end > observation_end:
            if parent and not service:
                used_parents.discard(parent)
            rejected["observation boundary"] += 1
            continue
        reservations = [(caller["user_id"], stamp, end)]
        if not service:
            reservations.append((callee["user_id"], stamp, end))
        elif service["status"] == "served":
            service_start = stamp + timedelta(milliseconds=service["wait_ms"])
            release = end + timedelta(seconds=queue.rules["wrap_up_seconds"])
            reservations.append((callee["user_id"], service_start, release))
        if any(not calendar.fits(*reservation) for reservation in reservations):
            if parent and not service:
                used_parents.discard(parent)
            rejected["endpoint reservation overlap"] += 1
            continue
        for reservation in reservations:
            calendar.reserve(*reservation)
        if service:
            queue.commit(session, service)
        pair = tuple(sorted((session["caller_id"], session["callee_id"])))
        detail = {"session_id": uid, "category": decision.category, "pattern": decision.pattern,
                  "relationship": decision.relationship, "parent_session_id": decision.parent,
                  "prior_pair_calls": pair_counts[pair]}
        if "hierarchy" in cfg or queue:
            detail.update(reporting_relation=reporting_relation(caller, callee),
                          queue_wait_ms=service["wait_ms"] if service else None,
                          queue_status=service["status"] if service else None)
        if early_rng is not None:
            detail.update(early_media_duration_ms=early_ms, early_media_packet_count=early_packets)
        daily_counts[(stamp.date(), session["caller_id"])] += 1
        pair_counts[pair] += 1
        sessions.append(session)
        context.append(detail)
        history.append((session, detail, stamp))
    if len(sessions) != target:
        raise ValueError(f"Requested {target} sessions but only {len(sessions)} fit the sampled schedule "
                         f"after bounded replenishment. Rejected arrivals: {dict(rejected)}")
    return sessions, context


def primary_calendar(cfg, sessions, context):
    calendar = LineCalendar(cfg.get("line_capacity", 1))
    for row, detail in zip(sessions, context, strict=True):
        start, end = (datetime.fromisoformat(row[k]) for k in ("start_time", "end_time"))
        calendar.reserve(row["caller_id"], start, end)
        if detail.get("queue_status") == "abandoned":
            continue
        if detail.get("queue_status") == "served":
            start += timedelta(milliseconds=detail["queue_wait_ms"])
            end += timedelta(seconds=cfg["queue"]["wrap_up_seconds"])
        calendar.reserve(row["callee_id"], start, end)
    return calendar


def on_shift(user, start, end, zone):
    cursor = start
    while cursor < end:
        local = cursor.astimezone(zone)
        if not active(user, local):
            return False
        cursor += timedelta(hours=1) - timedelta(minutes=local.minute, seconds=local.second,
                                                 microseconds=local.microsecond)
    return True


def attendance_proposal(cfg, settings, session, uid, support):
    sid = session["session_id"]
    rng = lambda purpose: conference_rng(cfg["seed"], sid, uid, purpose)
    answer = datetime.fromisoformat(session["answer_time"])
    end = datetime.fromisoformat(session["end_time"])
    minimum = settings["min_attendance_ms"]
    rules = settings["support" if support else "enterprise"]
    late = support or rng("late").random() < rules["late_join_probability"]
    early = not support and rng("early").random() < rules["early_leave_probability"]
    rejoin = not support and rng("rejoin").random() < rules["rejoin_probability"]
    delay_key = "join_after_answer_ms_range" if support else "late_join_delay_ms_range"
    low, high = rules[delay_key]
    delay = rng("join_delay").randint(max(low, int(support and high > 0)), high) if late else 0
    before_end = rng("leave_offset").randint(*rules["leave_before_end_ms_range"]) if early else 0
    gap = rng("gap").randint(*rules["rejoin_gap_ms_range"]) if rejoin else 0
    available = session["connected_duration_ms"] - delay - before_end
    plan = dict(user_id=uid, late_join=late, early_leave=early, rejoin=rejoin, join_delay_ms=delay,
                leave_before_end_ms=before_end, rejoin_gap_ms=gap, intervals=[])
    if (support and delay == 0) or available < minimum or (rejoin and available < 2 * minimum + gap):
        return plan
    start = answer + timedelta(milliseconds=delay)
    finish = end - timedelta(milliseconds=before_end)
    spans = [(start, finish)]
    if rejoin:
        split = start + timedelta(milliseconds=rng("split").randint(minimum, available - gap - minimum))
        spans = [(start, split), (split + timedelta(milliseconds=gap), finish)]
    plan["intervals"] = [dict(interval_index=i, joined_at=iso_utc(a), left_at=iso_utc(b))
                         for i, (a, b) in enumerate(spans)]
    return plan


def schedule_conferences(cfg, model, settings, users, sessions, context):
    tables = direct_sidecars(sessions, context, model)
    calendar = primary_calendar(cfg, sessions, context)
    details = {row["session_id"]: row for row in context}
    support = "queue" in cfg
    rules = settings["support" if support else "enterprise"]
    zone = clock_zone(cfg["timezone"])
    answered = (s for s in tables["sessions_v2"] if s["answer_time"])
    for s in sorted(answered, key=lambda row: (row["answer_time"], row["session_id"])):
        sid = s["session_id"]
        detail = details[sid]
        if support:
            if detail.get("queue_status") != "served":
                continue
        elif detail["category"] not in rules["eligible_categories"]:
            continue
        selected = conference_rng(cfg["seed"], sid, "", "selection").random() < rules["selection_probability"]
        decision = dict(session_id=sid, conference_id=None, selected=selected, decision="not_selected",
                        requested_humans=None, candidates=[])
        tables["conference_decisions"].append(decision)
        # Evaluate support availability even on unselected offers. This supplies the
        # opportunity denominator for the realized barge-in target without reserving a line.
        if not selected and not support:
            continue
        if support:
            target = 3
            order = supervisor_candidates(users, s["callee_id"], rules["supervisor_roles"])
        else:
            target = conference_rng(cfg["seed"], sid, "", "size").randint(*rules["human_count_range"])
            order = enterprise_invitees(users, s, rules["invitee_weights"], cfg["seed"])
        decision["requested_humans"] = target if selected else None
        admitted = []
        for uid in order:
            plan = attendance_proposal(cfg, settings, s, uid, support)
            spans = [(datetime.fromisoformat(i["joined_at"]), datetime.fromisoformat(i["left_at"]))
                     for i in plan["intervals"]]
            if not spans:
                status = "insufficient_time"
            elif not all(on_shift(users[uid], a, b, zone) for a, b in spans):
                status = "off_shift"
            elif not all(calendar.fits(uid, a, b) for a, b in spans):
                status = "line_busy"
            else:
                status = "admitted" if selected else "available"
            plan["status"] = status
            decision["candidates"].append(plan)
            if status == "available":
                break
            if status == "admitted":
                for a, b in spans:
                    calendar.reserve(uid, a, b)
                admitted.append(plan)
                if len(admitted) == target - 2:
                    break
        if not selected:
            continue
        if not admitted:
            candidates = decision["candidates"]
            short = candidates and all(p["status"] == "insufficient_time" for p in candidates)
            decision["decision"] = "insufficient_time" if short else "no_available_candidate"
            continue
        bridge_start = min(p["intervals"][0]["joined_at"] for p in admitted)
        s.update(session_kind="support_barge_in" if support else "enterprise_meeting",
                 conference_id=f"{sid}/conference", mcu_start_time=bridge_start,
                 human_participant_count=2 + len(admitted))
        decision.update(decision="admitted", conference_id=s["conference_id"])
        for plan in admitted:
            tables["participants"].append(dict(participant_id=f"{sid}/{plan['user_id']}", session_id=sid,
                user_id=plan["user_id"], endpoint_kind="human", session_role="supervisor" if support else "invitee",
                can_send=True, can_receive=True, attendance_intervals=plan["intervals"], talk_spurts=[]))
    conference_media(cfg, model, settings, users, sessions, details, tables)
    return tables
