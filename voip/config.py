from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, timedelta, timezone
from pathlib import Path
from typing import NotRequired, TypedDict
import ipaddress
import json
import math
from statistics import NormalDist


ROOT = Path(__file__).resolve().parents[1]


MODEL_PATH = ROOT / "config" / "model.json"


DOCUMENTATION_NETWORKS = tuple(map(ipaddress.ip_network, (
    "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24"
)))


TEAMS = {
    "ceo": ["Executive"],
    "department_manager": ["Engineering", "Operations", "IT", "Finance", "Administration"],
    "external_contact": ["Partner North", "Partner South", "Partner West"],
    "support_manager": ["Support"],
    "team_lead": ["Support"],
    "employee": ["Engineering", "Operations", "IT"],
    "manager": ["Engineering", "Operations", "IT", "Support"],
    "administrative_staff": ["Administration"],
    "support_agent": ["Support"],
    "customer": ["Customer North", "Customer South", "Customer West"],
}


RELATIONSHIPS = ("frequent", "team", "manager_employee", "customer_support",
                 "external", "community", "cross_department", "random")


OUTCOMES = ("answered", "busy", "no_answer", "rejected", "failed", "canceled")


RETRY_OUTCOMES = {"busy", "no_answer", "failed"}


GRAPH_REVIEW_METRICS = (
    "cross_type_call_share", "intra_community_edge_density", "inter_community_edge_density",
    "connected_components", "average_degree", "repeat_call_share", "community_pair_agreement",
    "intra_community_call_share", "inter_community_call_share", "configured_community_modularity",
    "frequent_contact_realization",
)


GRAPH_REVIEW_GROUPS = ("community_sizes", "degree_histogram")


EXTENSION_ROLES = {
    "business": {"ceo", "department_manager", "external_contact", "support_manager", "team_lead"},
    "administrative": {"ceo", "department_manager", "employee", "support_manager", "team_lead"},
    "personal": {"external_contact"},
    "emergency": {"ceo", "department_manager", "external_contact"},
}


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def clock_zone(name):
    # Both supplied profiles use India Standard Time, which has no DST.
    zones = {"Asia/Kolkata": timezone(timedelta(hours=5, minutes=30), name),
             "UTC": timezone.utc}
    if name not in zones:
        raise ValueError(f"Unsupported timezone: {name!r}")
    return zones[name]


def session_target(cfg):
    if "sessions" in cfg:
        return cfg["sessions"]
    expected = cfg["avg_daily_outgoing"] * (sum(cfg["population"].values()) * cfg["days"])
    if not math.isfinite(expected):
        raise ValueError("avg_daily_outgoing produces a non-finite session target")
    return round(expected)


def outgoing_limit(cfg, role):
    return cfg.get("max_daily_outgoing_by_role", {}).get(role, cfg["max_daily_outgoing"])


def verify_graph_review_ranges(ranges, population_size):
    if not isinstance(ranges, dict) or set(ranges) - set(GRAPH_REVIEW_METRICS + GRAPH_REVIEW_GROUPS):
        raise ValueError("graph_review_ranges must map supported graph metrics to review ranges")

    def verify_bounds(name, bounds, minimum, maximum, integer=False):
        if (not isinstance(bounds, list) or len(bounds) != 2
                or any(type(value) not in ((int,) if integer else (int, float))
                       or not minimum <= value <= maximum for value in bounds)
                or bounds[0] > bounds[1]):
            kind = "integer " if integer else ""
            raise ValueError(f"{name} review range must be {kind}[minimum, maximum] "
                             f"within [{minimum}, {maximum}]")

    for name, bounds in ranges.items():
        if name in GRAPH_REVIEW_GROUPS:
            if not isinstance(bounds, dict):
                raise ValueError(f"{name} review ranges must be a mapping")
            for key, item in bounds.items():
                if not isinstance(key, str) or not key.strip():
                    raise ValueError(f"Invalid {name} review key: {key!r}")
                if name == "degree_histogram":
                    if (not key.isascii() or not key.isdecimal()
                            or len(key) > len(str(population_size - 1))
                            or int(key) >= population_size or str(int(key)) != key):
                        raise ValueError(f"Invalid {name} review key: {key!r}")
                verify_bounds(f"{name}.{key}", item, 0, population_size, integer=True)
        elif name == "connected_components":
            verify_bounds(name, bounds, 1, population_size, integer=True)
        elif name == "average_degree":
            verify_bounds(name, bounds, 0, population_size - 1)
        elif name == "configured_community_modularity":
            verify_bounds(name, bounds, -1, 1)
        else:
            verify_bounds(name, bounds, 0, 1)


def media_options(cfg, model, category, signaling, window=None):
    weights = combine(cfg["codecs"], category["codecs"])
    compatibility = model["compatibility"][signaling]
    options = {}
    for medium, weight in cfg["media"].items():
        codecs = {codec: value for codec, value in weights.items()
                  if value > 0 and codec in compatibility.get(medium, ())
                  and (window is None or model["codec_packet_ms"][codec] <= window)}
        if weight and codecs:
            options[medium] = codecs
    return options


def require_fields(value, keys, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    missing = set(keys) - value.keys()
    if missing:
        raise ValueError(f"{label} missing required field(s): {', '.join(sorted(missing))}")


def finite_number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def verify_profile_fields(cfg):
    require_fields(cfg, Scenario.__required_keys__, "profile")
    for field in ("org", "timezone", "start_date"):
        if not isinstance(cfg[field], str) or not cfg[field].strip():
            raise ValueError(f"{field} must be a nonempty string")
    if type(cfg["seed"]) not in (int, str, float):
        raise ValueError("seed must be a number or string")
    if "scenario_id" in cfg:
        sid = cfg["scenario_id"]
        if not isinstance(sid, str) or not sid.strip():
            raise ValueError("scenario_id must be a nonempty string")
        if sid == "enterprise" and ("hierarchy" not in cfg or "queue" in cfg):
            raise ValueError("scenario_id enterprise requires the hierarchy extension")
        if sid == "customer-support" and "queue" not in cfg:
            raise ValueError("scenario_id customer-support requires the queue extension")
    if type(cfg["frequent_contacts"]) is not int or cfg["frequent_contacts"] < 0:
        raise ValueError("frequent_contacts must be a nonnegative integer")
    for key in ("population", "categories", "relationships", "outcomes", "signaling", "media",
                "codecs", "hour_weights", "early_media"):
        if key in cfg:
            require_fields(cfg[key], (), key)
    require_fields(cfg["network"], ("internal", "external"), "network")
    for key in ("peak_hours", "burst_hours", "periodic_hours", "day_weights"):
        if key in cfg and not isinstance(cfg[key], list):
            raise ValueError(f"{key} must be an array")
    for key in ("active_fraction", "frequent_fraction", "return_probability", "retry_probability",
                "weekend_weight", "off_peak_weight", "repeat_pair_weight"):
        if not finite_number(cfg[key]):
            raise ValueError(f"{key} must be a finite number")
    if "hierarchy" in cfg:
        factors = ("upward", "direct", "senior_peer", "cross_branch")
        require_fields(cfg["hierarchy"], factors, "hierarchy")
        for key in factors:
            if not finite_number(cfg["hierarchy"][key]) or cfg["hierarchy"][key] < 0:
                raise ValueError(f"Invalid hierarchy.{key}")
    if "queue" in cfg:
        timing = ("patience_median_seconds", "patience_sigma", "redial_window_minutes",
                  "service_target_seconds", "wrap_up_seconds", "redial_probability")
        require_fields(cfg["queue"], (*timing, "staffing"), "queue")
        share = cfg["queue"].get("service_target_share", .8)
        if not finite_number(share) or not 0 <= share <= 1:
            raise ValueError("queue.service_target_share must be in [0, 1]")
        require_fields(cfg["queue"]["staffing"], (), "queue.staffing")
        for key in timing:
            if not finite_number(cfg["queue"][key]):
                raise ValueError(f"Invalid queue.{key}")
    if "duration_model" in cfg:
        settings = cfg["duration_model"]
        require_fields(settings, ("kind",), "duration_model")
        parameters = {"lomax": ("shape", "scale_seconds"), "lognormal": ("median_seconds", "sigma")}
        if not isinstance(settings["kind"], str) or settings["kind"] not in parameters:
            raise ValueError("duration_model.kind must be lomax or lognormal")
        for key in parameters[settings["kind"]]:
            value = settings.get(key)
            if not finite_number(value) or (value < 0 if key == "sigma" else value <= 0):
                raise ValueError(f"Invalid duration_model.{key}")


def duration_quantile(settings, bounds, probability):
    """Base seconds at a quantile of the category-truncated duration law."""
    low, high = bounds
    if settings is None:
        return low + min(high - low, int(probability * (high - low + 1)))
    if settings["kind"] == "lomax":
        scale, shape = settings["scale_seconds"], settings["shape"]
        if low == high:
            raise ValueError("duration_model has no Lomax mass inside zero-width bounds")
        # Conditional survival relative to low avoids subtracting two CDFs near one.
        span = math.log1p((high - low) / (low + scale))
        relative_mass = -math.expm1(-shape * span)
        exponent = -math.log1p(-probability * relative_mass) / shape
        return low + (low + scale) * math.expm1(exponent)
    center, sigma = settings["median_seconds"], settings["sigma"]
    if not sigma:
        if low <= center <= high:
            return center
        raise ValueError("duration_model median outside category bounds with zero variance")
    normal = NormalDist()
    # Reflect upper-tail intervals so their CDF endpoints do not both round to one.
    zlow, zhigh = [(math.log(x) - math.log(center)) / sigma if x else -math.inf for x in bounds]
    reflected = zlow > 0
    if reflected:
        zlow, zhigh = -zhigh, -zlow
        probability = 1 - probability
    left, right = [.5 * math.erfc(-z / math.sqrt(2)) for z in (zlow, zhigh)]
    point = left + probability * (right - left)
    if left == right:
        raise ValueError("duration_model has no representable lognormal mass inside category bounds")
    if point <= left:
        return high if reflected else low
    if point >= right:
        return low if reflected else high
    z = normal.inv_cdf(point)
    return math.exp(math.log(center) + sigma * (-z if reflected else z))


def verify_model_fields(cfg, model):
    require_fields(model, Model.__required_keys__, "model")
    for key in Model.__required_keys__:
        require_fields(model[key], (), f"model.{key}")
    require_fields(model["activity"], ("low", "medium", "high"), "model.activity")
    require_fields(model["behavior"], ("low", "medium", "high", "burst", "periodic"), "model.behavior")
    for key, value in model["activity"].items():
        if not finite_number(value) or value < 0:
            raise ValueError(f"Invalid model.activity.{key}")
    for profile, modifiers in model["behavior"].items():
        require_fields(modifiers, (), f"model.behavior.{profile}")
        if any(not finite_number(v) or v < 0 for v in modifiers.values()):
            raise ValueError(f"Invalid model.behavior.{profile} multipliers")
    required_patterns = set()
    if cfg["return_probability"]:
        required_patterns.add("return")
    if cfg["retry_probability"]:
        required_patterns.add("retry")
    if "queue" in cfg and cfg["categories"].get("support"):
        required_patterns.update(("routine", "burst"))
        if cfg["queue"]["redial_probability"]:
            required_patterns.add("retry")
        if not cfg["relationships"].get("customer_support"):
            raise ValueError("Queued support requires a positive relationships.customer_support weight")
    require_fields(model["patterns"], required_patterns, "model.patterns")
    for pattern, multiplier in model["patterns"].items():
        if not finite_number(multiplier) or multiplier <= 0:
            raise ValueError(f"Invalid model.patterns.{pattern} duration multiplier")
    for signal, media in model["compatibility"].items():
        require_fields(media, (), f"model.compatibility.{signal}")
        for protocol, codecs in media.items():
            if (not isinstance(codecs, list)
                    or any(not isinstance(c, str) or c not in model["codec_packet_ms"] for c in codecs)):
                raise ValueError(f"Invalid codec list for model.compatibility.{signal}.{protocol}")
    for name, rule in model["categories"].items():
        label = f"model.categories.{name}"
        require_fields(rule, ("seconds", "hours", "roles", "patterns", "signaling", "codecs", "outcome"), label)
        for key in ("seconds", "hours"):
            bounds = rule[key]
            if (not isinstance(bounds, list) or len(bounds) != 2
                    or any(not finite_number(n) for n in bounds) or not 0 <= bounds[0] <= bounds[1]
                    or ((key == "hours" or "duration_model" not in cfg)
                        and any(type(n) is not int for n in bounds))
                    or (key == "hours" and not bounds[0] < bounds[1] <= 24)):
                raise ValueError(f"Invalid {label}.{key} bounds")
        for field in ("patterns", "signaling", "codecs", "outcome"):
            require_fields(rule[field], (), f"{label}.{field}")
        if not isinstance(rule["roles"], list) or any(not isinstance(role, str) for role in rule["roles"]):
            raise ValueError(f"{label}.roles must be an array")
        if (not rule["patterns"] or set(rule["patterns"]) - model["patterns"].keys()
                or any(not finite_number(v) or v < 0 for v in rule["patterns"].values())
                or not any(rule["patterns"].values())):
            raise ValueError(f"Invalid {label}.patterns")


def normalize_hours(values, field, minimum, maximum):
    normalized = {}
    for key, value in values.items():
        if not isinstance(key, str) or not key.isascii() or not key.isdecimal():
            raise ValueError(f"Invalid hour {key!r} in {field}")
        hour = key.lstrip("0") or "0"
        if len(hour) > 2 or not minimum <= int(hour) <= maximum:
            raise ValueError(f"Invalid hour {key!r} in {field}")
        if hour in normalized:
            raise ValueError(f"Duplicate hour {hour!r} in {field} after normalizing {key!r}")
        normalized[hour] = value
    return normalized


def configured_hours(cfg):
    """Positive traffic weights by local observation day and hour."""
    weekday = date.fromisoformat(cfg["start_date"]).weekday()
    for day in range(cfg["days"]):
        dow = (weekday + day) % 7
        for hour in range(24):
            if "hour_weights" in cfg:
                weight = cfg["day_weights"][dow] * cfg["hour_weights"].get(str(hour), 0)
            else:
                weight = 1 if hour in cfg["peak_hours"] else cfg["off_peak_weight"]
                if dow >= 5:
                    weight *= cfg["weekend_weight"]
            if weight:
                yield day, hour, weight


def category_hours(cfg, name, rule):
    if name == "support" and "queue" in cfg:
        return {int(hour) for hour in cfg["queue"]["staffing"]}
    return range(*rule["hours"])


def answered_duration_fits(cfg, model, name, rule, intervals, outcomes):
    queued = name == "support" and "queue" in cfg
    hours = category_hours(cfg, name, rule)
    settings = cfg.get("duration_model", {})
    low = settings["median_seconds"] if settings.get("sigma") == 0 else rule["seconds"][0]
    ordinary = {p for p, weight in rule["patterns"].items()
                if weight and p not in {"retry", "return"} and
                any(profile.get(p, 1) > 0 for profile in model["behavior"].values())}
    for day, hour, _ in configured_hours(cfg):
        if hour not in hours:
            continue
        available_ms = ((cfg["days"] - day) * 24 - hour) * 3_600_000
        patterns = {"burst" if hour in cfg["peak_hours"] else "routine"} if queued else ordinary
        # A return requires an earlier answered call in the same category.
        # A retry can produce its first answer after an unsuccessful attempt.
        retry = (cfg["queue"]["redial_probability"] if queued else
                 cfg["retry_probability"] and any(outcomes.get(k) for k in RETRY_OUTCOMES))
        if retry and session_target(cfg) >= 2:
            patterns = patterns | {"retry"}
        for pattern in patterns:
            ms = low * model["patterns"][pattern] * 1000
            # At least 600 ms of ringing/setup, and a preceding arrival for retries.
            overhead = 600 + (2000 if queued else 1000) * (pattern == "retry")
            if math.isfinite(ms) and any(max(1, round(ms / p)) * p + overhead <= available_ms
                                         for p in intervals):
                return True
    return False


CONFERENCE_DEFAULTS = {
    "enabled": False, "topology": "audio_mcu", "min_attendance_ms": 1000,
    "enterprise": {
        "eligible_categories": ["business", "administrative"], "selection_probability": .15,
        "human_count_range": [3, 6], "invitee_weights": {"reporting_line": 4, "same_department": 2, "other_internal": 1},
        "late_join_probability": .30, "late_join_delay_ms_range": [5000, 30000],
        "early_leave_probability": .20, "leave_before_end_ms_range": [5000, 30000],
        "rejoin_probability": .10, "rejoin_gap_ms_range": [2000, 10000],
    },
    "support": {"selection_probability": .10, "join_after_answer_ms_range": [5000, 30000],
                "supervisor_roles": ["team_lead", "support_manager"]},
    "speech": {"talk_ms_range": [400, 2400], "silence_ms_range": [300, 1800]},
    "media": {"codec_weights_by_role": {}, "network_profiles": {"default": {}}, "network_profile_by_role": {}},
    "quality": {"mos_model_id": None},
}


def conference_settings(cfg, model):
    """Build and validate a separate effective config. The original profile is hash input."""
    from .trace import DEFAULT_NETWORK, MAX_TIMING_MS

    supplied = cfg.get("conference", {})
    require_fields(supplied, (), "conference")
    settings = deepcopy(CONFERENCE_DEFAULTS)
    for key, value in supplied.items():
        if key not in settings:
            raise ValueError(f"Unknown conference setting {key}")
        if isinstance(settings[key], dict):
            require_fields(value, (), f"conference.{key}")
            if value.keys() - settings[key].keys():
                raise ValueError(f"Unknown conference.{key} setting")
            settings[key].update(deepcopy(value))
        else:
            settings[key] = value
    if type(settings["enabled"]) is not bool or settings["topology"] != "audio_mcu":
        raise ValueError("Invalid conference enabled flag or topology")
    if not settings["enabled"] and supplied.keys() <= {"enabled", "topology"}:
        return settings
    if type(settings["min_attendance_ms"]) is not int or settings["min_attendance_ms"] < 1:
        raise ValueError("Invalid conference.min_attendance_ms")
    if settings["quality"]["mos_model_id"] is not None:
        raise ValueError("No conference MOS model is implemented")
    enterprise, support, media = (settings[k] for k in ("enterprise", "support", "media"))
    for section in (enterprise, support, settings["speech"]):
        for key, value in section.items():
            if key.endswith("_probability") and (not finite_number(value) or not 0 <= value <= 1):
                raise ValueError(f"Invalid conference {key}")
            if key.endswith("_range"):
                minimum = {"human_count_range": 3, "talk_ms_range": 1, "silence_ms_range": 1,
                           "rejoin_gap_ms_range": 1}.get(key, 0)
                if (not isinstance(value, list) or len(value) != 2 or any(type(x) is not int for x in value)
                        or not minimum <= value[0] <= value[1]):
                    raise ValueError(f"Invalid conference {key}")

    def names(values, allowed, label):
        if (not isinstance(values, list) or not values or any(type(v) is not str or v not in allowed for v in values)
                or len(values) != len(set(values))):
            raise ValueError(f"Invalid conference {label}")

    def weights(values, allowed, label):
        require_fields(values, (), label)
        if (values.keys() - set(allowed) or any(not finite_number(v) or v < 0 for v in values.values())
                or not any(values.values())):
            raise ValueError(f"Invalid conference {label}")

    names(enterprise["eligible_categories"], model["categories"], "eligible_categories")
    supervisors = {"team_lead", "support_manager"}
    if "queue" in cfg and settings["enabled"]:
        supervisors &= {role for role, count in cfg["population"].items() if count > 0}
    names(support["supervisor_roles"], supervisors, "supervisor_roles")
    weights(enterprise["invitee_weights"], CONFERENCE_DEFAULTS["enterprise"]["invitee_weights"], "invitee_weights")
    for key in media:
        require_fields(media[key], (), f"conference.media.{key}")
    profiles = {"default": {}} | media["network_profiles"]
    base = cfg.get("trace_network", {})
    require_fields(base, (), "trace_network")
    for key, overrides in profiles.items():
        require_fields(overrides, (), "network profile")
        network = DEFAULT_NETWORK | base | overrides
        if not isinstance(key, str) or not key.strip() or network.keys() != DEFAULT_NETWORK.keys():
            raise ValueError(f"Invalid conference network profile {key}")
        for field, value in network.items():
            limit = 1 if field.endswith("probability") else MAX_TIMING_MS
            if not finite_number(value) or not 0 <= value <= limit:
                raise ValueError(f"Invalid {key}.{field}")
        profiles[key] = network
    media["network_profiles"] = profiles
    if settings["enabled"]:
        formats = model.get("rtp_formats", {})
        for codec, weight in cfg["codecs"].items():
            if not weight:
                continue
            fmt = formats.get(codec) if isinstance(formats, dict) else None
            require_fields(fmt, ("clock_hz", "payload_type", "frame_ms"), f"rtp_formats.{codec}")
            hz, payload, frame = fmt["clock_hz"], fmt["payload_type"], fmt["frame_ms"]
            ptime = model["codec_packet_ms"][codec]
            if (type(hz) is not int or not 0 < hz < 2**32 or type(payload) is not int
                    or not 0 <= payload <= 127 or not finite_number(frame) or frame <= 0
                    or ptime % frame or hz * ptime % 1000):
                raise ValueError(f"Incompatible conference RTP format for {codec}")
    for role, paths in media["network_profile_by_role"].items():
        require_fields(paths, (), "network_profile_by_role")
        if (role not in cfg["population"] or paths.keys() - {"uplink", "downlink"}
                or any(type(v) is not str or v not in profiles for v in paths.values())):
            raise ValueError(f"Invalid conference network_profile_by_role for {role}")
    for role, codecs in media["codec_weights_by_role"].items():
        weights(codecs, cfg["codecs"], "codec_weights_by_role")
        if role not in cfg["population"]:
            raise ValueError(f"Unknown conference codec role {role}")
        for name, weight in cfg["categories"].items():
            if not weight or name not in (["support"] if "queue" in cfg else enterprise["eligible_categories"]):
                continue
            rule = model["categories"][name]
            for signal, enabled in combine(cfg["signaling"], rule["signaling"]).items():
                if enabled:
                    for transport, options in media_options(cfg, model, rule, signal).items():
                        if not any(codecs.get(c, 0) for c in options):
                            raise ValueError(f"No compatible conference codec for {role}/{name}/{signal}/{transport}")
    return settings


def verify_config(cfg, model):
    verify_profile_fields(cfg)
    verify_model_fields(cfg, model)

    def weights(name, allowed):
        values = cfg[name]
        if (not values or set(values) - set(allowed)
                or any(not finite_number(v) or v < 0
                       for v in values.values()) or not sum(values.values())):
            raise ValueError(f"Invalid weights for {name}")

    for name, allowed in (
        ("categories", model["categories"]), ("relationships", RELATIONSHIPS),
        ("outcomes", OUTCOMES), ("signaling", model["compatibility"]),
        ("media", ("RTP", "SRTP")), ("codecs", model["codec_packet_ms"]),
    ):
        weights(name, allowed)
    if (type(cfg["days"]) is not int or cfg["days"] < 1
            or type(cfg["max_daily_outgoing"]) is not int or cfg["max_daily_outgoing"] < 1
            or set(cfg["population"]) - TEAMS.keys()
            or any(type(n) is not int or n < 0 for n in cfg["population"].values())
            or sum(cfg["population"].values()) < 2):
        raise ValueError("Invalid population, observation window or scale")
    if type(cfg.get("line_capacity", 1)) is not int or cfg.get("line_capacity", 1) < 1:
        raise ValueError("line_capacity must be a positive integer")
    verify_graph_review_ranges(cfg.get("graph_review_ranges", {}), sum(cfg["population"].values()))
    if ("sessions" in cfg) == ("avg_daily_outgoing" in cfg):
        raise ValueError("Specify exactly one of sessions or avg_daily_outgoing")
    if "sessions" in cfg and (type(cfg["sessions"]) is not int or cfg["sessions"] < 1):
        raise ValueError("sessions must be a positive integer")
    role_caps = cfg.get("max_daily_outgoing_by_role", {})
    if (not isinstance(role_caps, dict) or set(role_caps) - cfg["population"].keys()
            or any(type(cap) is not int or cap < 1 for cap in role_caps.values())):
        raise ValueError("Daily outgoing cap overrides must be positive integers for configured roles")
    role_weights = cfg.get("outgoing_role_weights", {})
    if (not isinstance(role_weights, dict) or set(role_weights) - cfg["population"].keys()
            or any(type(weight) not in (int, float) or not math.isfinite(weight) or weight <= 0
                   for weight in role_weights.values())):
        raise ValueError("Outgoing role weights must be finite and positive for configured roles")
    if "avg_daily_outgoing" in cfg:
        average = cfg["avg_daily_outgoing"]
        if (type(average) not in (int, float) or not math.isfinite(average)
                or average <= 0 or session_target(cfg) < 1):
            raise ValueError("avg_daily_outgoing must be finite, positive, and produce at least one session")
    for name in ("active_fraction", "frequent_fraction", "return_probability",
                 "retry_probability", "weekend_weight", "off_peak_weight"):
        if not 0 <= cfg[name] <= 1 or (name == "active_fraction" and not cfg[name]):
            raise ValueError(f"{name} is outside its allowed range")
    for name in ("peak_hours", "periodic_hours", "burst_hours"):
        if any(type(hour) is not int or not 0 <= hour <= 23 for hour in cfg[name]):
            raise ValueError(f"Invalid {name}")
    if cfg["repeat_pair_weight"] < 1 or not math.isfinite(cfg["repeat_pair_weight"]):
        raise ValueError("repeat_pair_weight must be finite and at least one")
    date.fromisoformat(cfg["start_date"])
    clock_zone(cfg["timezone"])
    if "hierarchy" in cfg and (cfg["population"].get("ceo") != 1
                               or cfg["population"].get("department_manager", 0) != len(TEAMS["department_manager"])):
        raise ValueError("The enterprise profile requires one CEO and one manager for each department")
    if "queue" in cfg and (cfg["population"].get("support_manager") != 1
                           or not all(cfg["population"].get(role, 0) for role in ("team_lead", "support_agent", "customer"))):
        raise ValueError("The queue profile requires a manager, team leads, agents and customers")
    staffing = None
    if "queue" in cfg:
        queue = cfg["queue"]
        staffing = normalize_hours(queue["staffing"], "queue.staffing", 8, 21)
        if (not all(cfg["outcomes"].get(outcome, 0) for outcome in ("answered", "canceled"))
                or not staffing or any(type(count) is not int or count < 1 for count in staffing.values())
                or not 0 <= queue["redial_probability"] <= 1
                or min(queue["patience_median_seconds"], queue["patience_sigma"],
                       queue["redial_window_minutes"], queue["service_target_seconds"]) <= 0
                or queue["wrap_up_seconds"] < 0):
            raise ValueError("Invalid queue staffing, outcome, or timing settings")
    hour_weights = None
    if "hour_weights" in cfg:
        hour_weights = normalize_hours(cfg["hour_weights"], "hour_weights", 0, 23)
        if (len(cfg.get("day_weights", [])) != 7 or
                any(not finite_number(v) or v < 0 for v in cfg["day_weights"]) or
                not sum(cfg["day_weights"]) or not hour_weights or
                any(not finite_number(v) or v < 0 for v in hour_weights.values())):
            raise ValueError("Invalid hourly or day-of-week traffic weights")
    if "early_media" in cfg:
        early = cfg["early_media"]
        for name in ("ringback_probability", "queue_announcement_probability"):
            probability = early.get(name)
            if type(probability) not in (int, float) or not 0 <= probability <= 1:
                raise ValueError(f"Invalid early media {name}")
        if type(early.get("max_duration_ms")) is not int or early["max_duration_ms"] < 1:
            raise ValueError("Invalid early media max_duration_ms")
    networks = {kind: ipaddress.ip_network(cfg["network"][kind])
                for kind in ("internal", "external")}
    if (any(n.version != 4 or not any(n.subnet_of(block) for block in DOCUMENTATION_NETWORKS)
            for n in networks.values()) or networks["internal"].overlaps(networks["external"])):
        raise ValueError("Use disjoint RFC 5737 documentation subnets")
    for signaling, weight in cfg["signaling"].items():
        if weight and not any(
            cfg["media"].get(media, 0) and any(cfg["codecs"].get(codec, 0) for codec in codecs)
            for media, codecs in model["compatibility"][signaling].items()
        ):
            raise ValueError(f"No enabled media/codec combination for {signaling}")
    for codec, interval in model["codec_packet_ms"].items():
        if type(interval) is not int or interval <= 0:
            raise ValueError(f"Invalid packet interval for {codec}")
    if staffing is not None:
        cfg["queue"] = {**cfg["queue"], "staffing": staffing}
    if hour_weights is not None:
        cfg["hour_weights"] = hour_weights
    answer_feasibility = []
    for name, category in model["categories"].items():
        for field in ("codecs", "signaling", "outcome"):
            for value in category[field].values():
                if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                    raise ValueError(f"Invalid {field} multiplier for {name}")
        if not cfg["categories"].get(name):
            continue
        signals = combine(cfg["signaling"], category["signaling"])
        outcomes = combine(cfg["outcomes"], category["outcome"])
        queued = name == "support" and "queue" in cfg
        if queued or outcomes.get("answered", 0) > 0:
            for probability in (.001, .999):
                duration_quantile(cfg.get("duration_model"), category["seconds"], probability)
        if not any(signals.values()) or (not queued and not any(outcomes.values())):
            raise ValueError(f"No reachable signaling or outcome for {name}")
        if queued or outcomes.get("answered"):
            intervals = set()
            for signaling, weight in signals.items():
                if weight:
                    options = media_options(cfg, model, category, signaling)
                    if not options:
                        raise ValueError(f"No answered-call media for {name} with {signaling}")
                    intervals.update(model["codec_packet_ms"][codec] for codecs in options.values() for codec in codecs)
            answer_feasibility.append(answered_duration_fits(cfg, model, name, category, intervals, outcomes))
    if answer_feasibility and not any(answer_feasibility):
        raise ValueError("No reachable answered duration fits the observation window")
    if "conference" in cfg:
        conference_settings(cfg, model)
    return networks


def choose(rng, weights, audit=None, label=None, groups=None):
    enabled = {key: weight for key, weight in weights.items() if weight > 0}
    total = sum(enabled.values())
    if not total:
        raise ValueError(f"No eligible choices for {label or 'weighted selection'}")
    if audit is not None:
        expected_weights = enabled
        if groups is not None:
            expected_weights = Counter()
            for key, weight in enabled.items():
                expected_weights[groups[key]] += weight
        for key, weight in expected_weights.items():
            probability = weight / total
            audit["expected"][label][key] += probability
            audit["variance"][label][key] += probability * (1 - probability)
    choice = rng.choices(list(enabled), list(enabled.values()))[0]
    if audit is not None:
        audit["observed"][label][groups[choice] if groups is not None else choice] += 1
    return choice


def combine(base, multipliers):
    return {key: weight * multipliers.get(key, 1) for key, weight in base.items()}


class Scenario(TypedDict):
    conference: NotRequired[dict]
    scenario_id: NotRequired[str]
    seed: int
    population: dict[str, int]
    categories: dict[str, float]
    timezone: str
    days: int
    line_capacity: NotRequired[int]
    sessions: NotRequired[int]
    avg_daily_outgoing: NotRequired[float]
    start_date: str
    active_fraction: float
    max_daily_outgoing: int
    max_daily_outgoing_by_role: NotRequired[dict[str, int]]
    outgoing_role_weights: NotRequired[dict[str, float]]
    peak_hours: list[int]
    periodic_hours: list[int]
    burst_hours: list[int]
    off_peak_weight: float
    weekend_weight: float
    repeat_pair_weight: float
    return_probability: float
    retry_probability: float
    frequent_contacts: int
    frequent_fraction: float
    outcomes: dict[str, float]
    signaling: dict[str, float]
    media: dict[str, float]
    codecs: dict[str, float]
    relationships: dict[str, float]
    network: dict[str, str]
    org: str
    hour_weights: NotRequired[dict[str, float]]
    day_weights: NotRequired[list[float]]
    hierarchy: NotRequired[dict]
    queue: NotRequired[dict]
    duration_model: NotRequired[dict]
    early_media: NotRequired[dict]
    graph_review_ranges: NotRequired[dict]
    trace_network: NotRequired[dict[str, float]]


class Model(TypedDict):
    categories: dict[str, dict]
    rtp_formats: NotRequired[dict[str, dict]]
    compatibility: dict[str, dict[str, list[str]]]
    codec_packet_ms: dict[str, int]
    patterns: dict[str, float]
    activity: dict[str, float]
    behavior: dict[str, dict[str, float]]


@dataclass(frozen=True)
class RunInputs:
    scenario: Scenario
    model: Model
    networks: dict[str, ipaddress.IPv4Network]

    @classmethod
    def load(cls, profile_path, model_path):
        profile, model = load_json(profile_path), load_json(model_path)
        return cls(profile, model, verify_config(profile, model))
