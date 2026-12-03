import random
from .config import EXTENSION_ROLES, RELATIONSHIPS, TEAMS, choose


def build_users(cfg, model, networks, rng, audit=None):
    addresses = {kind: iter(net.hosts()) for kind, net in networks.items()}
    extension_roles = EXTENSION_ROLES if "hierarchy" in cfg or "queue" in cfg else {}
    users = {}
    for role, count in cfg["population"].items():
        for _ in range(count):
            number = len(users) + 1
            uid = f"USR-{number:04d}"
            kind = "external" if role in {"customer", "external_contact"} else "internal"
            group = rng.choice(TEAMS[role])
            if "hierarchy" in cfg and role in {"department_manager", "employee"}:
                departments = TEAMS["department_manager"]
                group = departments[sum(u["role"] == role for u in users.values()) % len(departments)]
            organization = cfg["org"] if kind == "internal" else group
            early, late = rng.choice([(8, 17), (9, 18), (10, 20)])
            domain = "office.example" if kind == "internal" else "customers.example"
            try:
                address = str(next(addresses[kind]))
            except StopIteration as error:
                raise ValueError(f"Insufficient {kind} host addresses") from error
            users[uid] = {
                "user_id": uid, "user_type": kind, "extension": f"{2000 + number}",
                "sip_id": f"sip:{uid.lower()}@{domain}", "ip_address": address,
                "department": group if kind == "internal" else "",
                "organization": organization, "domain": domain, "community": group,
                "active_hours_local": [early, late],
                "activity_level": choose(rng, {"low": 25, "medium": 55, "high": 20},
                                         audit, "roster_activity"),
                "preferred_categories": [name for name, rule in model["categories"].items()
                                         if role in rule["roles"] or role in extension_roles.get(name, ())],
                "frequent_contacts": [],
                "active_days": choose(rng, {"weekdays": 50 if role == "support_agent" else 75,
                                           "weekends": 5, "both": 45 if role == "support_agent" else 20}),
                "role": role,
                "behavior_profile": choose(rng, {"low": 15, "medium": 40, "high": 15,
                                                 "burst": 15, "periodic": 15}),
                "active_in_observation": False,
            }
    ids = list(users)
    for uid in rng.sample(ids, max(1, round(len(ids) * cfg["active_fraction"]))):
        users[uid]["active_in_observation"] = True
    if "hierarchy" in cfg:
        ceo = next(u["user_id"] for u in users.values() if u["role"] == "ceo")
        managers = {u["department"]: u["user_id"] for u in users.values() if u["role"] == "department_manager"}
        for user in users.values():
            user["reports_to_user_id"] = (ceo if user["role"] == "department_manager" else
                                         managers.get(user["department"]) if user["role"] == "employee" else None)
    if "queue" in cfg:
        leads = [u for u in users.values() if u["role"] == "team_lead"]
        manager = next(u["user_id"] for u in users.values() if u["role"] == "support_manager")
        for i, lead in enumerate(leads):
            lead.update(community=f"Support team {i + 1}", reports_to_user_id=manager)
        agents = [u for u in users.values() if u["role"] == "support_agent"]
        for i, agent in enumerate(agents):
            lead = leads[i % len(leads)]
            agent.update(community=lead["community"], reports_to_user_id=lead["user_id"],
                         active_hours_local=[8, 16] if i % 2 == 0 else [14, 22], active_days="both")
        for user in users.values():
            user.setdefault("reports_to_user_id", None)
            if user["role"] == "customer":
                user.update(active_hours_local=[8, 22], active_days="both")
    for uid in rng.sample(ids, round(len(ids) * cfg["frequent_fraction"])):
        user = users[uid]
        pool = [other for other in ids if other != uid]
        for _ in range(min(cfg["frequent_contacts"], len(pool))):
            contact = choose(rng, {other: 4 if users[other]["community"] == user["community"] else 1
                                   for other in pool})
            pool.remove(contact)
            user["frequent_contacts"].append(contact)
    return users


def active(user, stamp):
    early, late = user["active_hours_local"]
    day = user["active_days"]
    return (user["active_in_observation"] and early <= stamp.hour < late
            and (day == "both" or (stamp.weekday() < 5) == (day == "weekdays")))


def reporting_relation(caller, callee):
    if caller.get("reports_to_user_id") == callee["user_id"]:
        return "upward"
    if callee.get("reports_to_user_id") == caller["user_id"]:
        return "downward"
    if caller["user_type"] != callee["user_type"]:
        return "external"
    return "same_community" if caller["community"] == callee["community"] else "cross_community"


def hierarchy_weight(cfg, caller, callee):
    tuning = cfg.get("hierarchy")
    if not tuning:
        return 1
    relation = reporting_relation(caller, callee)
    if relation == "upward":
        return tuning["direct"] * tuning["upward"]
    if relation == "downward":
        return tuning["direct"]
    if caller["role"] == callee["role"] == "department_manager":
        return tuning["senior_peer"]
    return tuning["cross_branch"] if relation == "cross_community" else 1


def relationship_pools(caller, candidates):
    pools = {name: [] for name in RELATIONSHIPS}
    for callee in candidates:
        same_team = bool(caller["department"]) and caller["department"] == callee["department"]
        role_pair = {caller["role"], callee["role"]}
        matches = (
            callee["user_id"] in caller["frequent_contacts"], same_team,
            (same_team and "manager" in role_pair and len(role_pair) == 2)
            or reporting_relation(caller, callee) in {"upward", "downward"},
            role_pair == {"customer", "support_agent"},
            caller["user_type"] != callee["user_type"],
            caller["community"] == callee["community"],
            bool(caller["department"] and callee["department"]) and not same_team, True,
        )
        for name, match in zip(RELATIONSHIPS, matches):
            if match:
                pools[name].append(callee)
    return pools


def conference_rng(seed, session_id, user_id, purpose):
    return random.Random(f"conference/v2|{seed}|{session_id}|{user_id}|{purpose}")


def enterprise_invitees(users, session, weights, seed):
    """Weighted sampling without replacement, independent of roster iteration order."""
    primary = [users[session[k]] for k in ("caller_id", "callee_id")]
    ranked = []
    for uid, user in users.items():
        if uid in (session["caller_id"], session["callee_id"]) or user["user_type"] != "internal":
            continue
        group = "other_internal"
        if any(user.get("reports_to_user_id") == p["user_id"] or p.get("reports_to_user_id") == uid for p in primary):
            group = "reporting_line"
        elif any(user["department"] == p["department"] for p in primary):
            group = "same_department"
        weight = weights.get(group, 0)
        if weight:
            rng = conference_rng(seed, session["session_id"], uid, "invite_order")
            ranked.append((rng.expovariate(weight), uid))
    return [uid for _, uid in sorted(ranked)]


def supervisor_candidates(users, agent_id, roles):
    result = []
    parent = users[agent_id].get("reports_to_user_id")
    for role in ("team_lead", "support_manager"):
        if parent not in users or users[parent]["role"] != role:
            break
        if role in roles:
            result.append(parent)
        parent = users[parent].get("reports_to_user_id")
    return result
