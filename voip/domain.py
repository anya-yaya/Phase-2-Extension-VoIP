from dataclasses import dataclass, fields
from datetime import datetime, timedelta, timezone
from types import UnionType
from typing import ClassVar, Literal, TypedDict, get_args, get_origin, is_typeddict
import math
import random


@dataclass(frozen=True, kw_only=True)
class SessionRecord:
    session_id: str
    caller_id: str
    callee_id: str
    caller_ip: str
    callee_ip: str
    start_time: str
    end_time: str
    duration_ms: int
    media_duration_ms: int
    ring_duration_ms: int
    signaling_protocol: str
    signaling_available: bool
    media_protocol: str | None
    codec: str | None
    call_outcome: str
    media_encryption_status: str
    packet_count: int
    wav_file_ref: str | None

    def export(self):
        return {field: getattr(self, field) for field in FIELDS}


FIELDS = [field.name for field in fields(SessionRecord)]


class AttendanceInterval(TypedDict):
    """Connected attendance over [joined_at, left_at), in canonical UTC."""
    interval_index: int
    joined_at: str
    left_at: str


class TalkSpurt(TypedDict):
    """Speech over [start_time, end_time) within one attendance interval."""
    interval_index: int
    start_time: str
    end_time: str


class VersionedRecord:
    columns: ClassVar[tuple[str, ...]]

    def export(self):
        return {key: getattr(self, key) for key in self.columns}

    @classmethod
    def read(cls, row):
        if not isinstance(row, dict) or set(row) != set(cls.columns):
            raise ValueError(f"Invalid {cls.__name__} columns")
        for field in fields(cls):
            if not matches_type(row[field.name], field.type):
                raise ValueError(f"Invalid {cls.__name__}.{field.name}")
        return cls(**row)


def matches_type(value, annotation):
    origin = get_origin(annotation)
    if origin is UnionType:
        return any(matches_type(value, item) for item in get_args(annotation))
    if origin is Literal:
        return value in get_args(annotation)
    if origin is list:
        return isinstance(value, list) and all(matches_type(x, get_args(annotation)[0]) for x in value)
    if is_typeddict(annotation):
        return (isinstance(value, dict) and value.keys() == annotation.__annotations__.keys()
                and all(matches_type(value[k], t) for k, t in annotation.__annotations__.items()))
    if annotation is float:
        return type(value) in (float, int) and math.isfinite(value)
    return type(value) is annotation


@dataclass(frozen=True, kw_only=True)
class SessionRecordV2(VersionedRecord):
    columns = (
        "session_id", "session_kind", "conference_id", "caller_id", "callee_id", "start_time",
        "end_time", "duration_ms", "ring_duration_ms", "call_outcome", "signaling_protocol",
        "signaling_available", "answer_time", "connected_duration_ms",
        "early_media_duration_ms", "mcu_start_time", "human_participant_count",
        "peak_concurrent_humans", "sent_packet_count",
    )
    session_id: str
    session_kind: Literal["two_party", "enterprise_meeting", "support_barge_in"]
    conference_id: str | None
    caller_id: str
    callee_id: str
    start_time: str
    end_time: str
    duration_ms: int
    ring_duration_ms: int
    call_outcome: str
    signaling_protocol: str
    signaling_available: bool
    answer_time: str | None
    connected_duration_ms: int
    early_media_duration_ms: int
    mcu_start_time: str | None
    human_participant_count: int
    peak_concurrent_humans: int
    sent_packet_count: int


@dataclass(frozen=True, kw_only=True)
class ParticipantRecord(VersionedRecord):
    columns = (
        "participant_id", "session_id", "endpoint_kind", "user_id", "session_role", "can_send",
        "can_receive", "attendance_intervals", "talk_spurts",
    )
    participant_id: str
    session_id: str
    endpoint_kind: Literal["human", "MCU_BRIDGE"]
    user_id: str | None
    session_role: Literal["caller", "callee", "host", "invitee", "customer", "agent", "supervisor", "bridge"]
    can_send: bool
    can_receive: bool
    attendance_intervals: list[AttendanceInterval]
    talk_spurts: list[TalkSpurt]


@dataclass(frozen=True, kw_only=True)
class MediaStreamRecord(VersionedRecord):
    columns = (
        "stream_id", "session_id", "sender_participant_id", "receiver_participant_id",
        "sender_interval_index", "receiver_interval_index", "phase", "path_kind", "start_time",
        "end_time", "codec", "media_protocol", "network_profile_id", "ptime_ms", "clock_hz",
        "payload_type", "ssrc", "sent_packet_count", "received_packet_count",
        "network_lost_packet_count", "late_discard_count", "reordered_packet_count",
        "receiver_jitter_ticks", "receiver_jitter_ms", "estimated_mos", "mos_model_id",
    )
    stream_id: str
    session_id: str
    sender_participant_id: str
    receiver_participant_id: str
    sender_interval_index: int | None
    receiver_interval_index: int | None
    phase: Literal["early", "connected"]
    path_kind: Literal["direct", "mcu_uplink", "mcu_downlink"]
    start_time: str
    end_time: str
    codec: str
    media_protocol: Literal["RTP", "SRTP"]
    network_profile_id: str
    ptime_ms: int
    clock_hz: int
    payload_type: int
    ssrc: int
    sent_packet_count: int
    received_packet_count: int | None
    network_lost_packet_count: int | None
    late_discard_count: int | None
    reordered_packet_count: int | None
    receiver_jitter_ticks: int | None
    receiver_jitter_ms: float | None
    estimated_mos: float | None
    mos_model_id: str | None


V2_TABLES = ("sessions_v2", "participants", "media_streams", "conference_decisions")


@dataclass(frozen=True)
class RoutingDecision:
    caller: dict
    callee: dict
    category: str
    pattern: str
    relationship: str
    parent: str | None
    service: dict | None


@dataclass(frozen=True)
class RandomStreams:
    roster: random.Random
    arrivals: random.Random
    routing: random.Random
    queue: random.Random
    duration: random.Random
    media: random.Random

    @classmethod
    def from_seed(cls, seed):
        return cls(**{name: random.Random(f"v2:{seed}:{name}") for name in cls.__annotations__})


def iso_utc(stamp):
    return stamp.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def direct_sidecars(sessions, context, model):
    """Represent existing attempts in the v2 contract before conference admission."""
    tables = {k: [] for k in V2_TABLES}
    details = {row["session_id"]: row for row in context}
    if len(details) != len(context) or details.keys() != {row["session_id"] for row in sessions}:
        raise ValueError("Invalid session context references")
    for row in sessions:
        uid = row["session_id"]
        detail = details[uid]
        early = detail.get("early_media_duration_ms", 0)
        connected = row["media_duration_ms"] - early
        end = datetime.fromisoformat(row["end_time"])
        answer = end - timedelta(milliseconds=connected)
        answer_time = iso_utc(answer) if connected else None
        session = SessionRecordV2(**{k: row[k] for k in SessionRecordV2.columns if k in row},
            session_kind="two_party", conference_id=None, answer_time=answer_time,
            connected_duration_ms=connected, early_media_duration_ms=early, mcu_start_time=None,
            human_participant_count=2 if connected else 0, peak_concurrent_humans=2 if connected else 0,
            sent_packet_count=row["packet_count"])
        tables["sessions_v2"].append(session.export())
        caller, callee = f"{uid}/P01", f"{uid}/P02"
        for pid, role in ((caller, "caller"), (callee, "callee")):
            intervals = [dict(interval_index=0, joined_at=answer_time, left_at=row["end_time"])] if connected else []
            tables["participants"].append(ParticipantRecord(participant_id=pid, session_id=uid,
                endpoint_kind="human", user_id=row[role + "_id"], session_role=role, can_send=True,
                can_receive=True, attendance_intervals=intervals, talk_spurts=[]).export())
        if not row["packet_count"]:
            continue
        codec = row["codec"]
        fmt = model.get("rtp_formats", {}).get(codec)
        if not fmt:
            raise ValueError(f"v2 streams require an RTP format for {codec}")
        ptime = model["codec_packet_ms"][codec]
        early_start = (datetime.fromisoformat(row["start_time"]) if detail.get("queue_status")
                       else answer - timedelta(milliseconds=row["ring_duration_ms"]))
        for i, (src, dst, phase, start, duration) in enumerate((
            (callee, caller, "early", early_start, early),
            (caller, callee, "connected", answer, connected),
            (callee, caller, "connected", answer, connected),
        ), 1):
            if duration:
                index = 0 if phase == "connected" else None
                tables["media_streams"].append(MediaStreamRecord(
                    stream_id=f"{uid}/S{i:02}", session_id=uid, sender_participant_id=src,
                    receiver_participant_id=dst, sender_interval_index=index, receiver_interval_index=index,
                    phase=phase, path_kind="direct", start_time=iso_utc(start),
                    end_time=iso_utc(start + timedelta(milliseconds=duration)), codec=codec,
                    media_protocol=row["media_protocol"], network_profile_id="default", ptime_ms=ptime,
                    clock_hz=fmt["clock_hz"], payload_type=fmt["payload_type"], ssrc=i,
                    sent_packet_count=duration // ptime, received_packet_count=None,
                    network_lost_packet_count=None, late_discard_count=None, reordered_packet_count=None,
                    receiver_jitter_ticks=None, receiver_jitter_ms=None, estimated_mos=None, mos_model_id=None).export())
    return tables


def validate_sidecars(tables, sessions, users, networks, traced):
    """Validate run-scoped references and return records in serialization field order."""
    if (not isinstance(tables, dict) or tables.keys() != set(V2_TABLES)
            or not all(isinstance(t, list) for t in tables.values())):
        raise ValueError("Expected four v2 array tables")

    def index(table, record, key):
        result = {}
        for row in tables[table]:
            item = record.read(row)
            uid = getattr(item, key)
            if not uid.strip() or uid in result:
                raise ValueError(f"Duplicate or empty {table}.{key}")
            result[uid] = item
        return result

    def stamp(value):
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None or iso_utc(parsed) != value:
            raise ValueError(f"Noncanonical UTC timestamp {value}")
        return parsed

    attempts = index("sessions_v2", SessionRecordV2, "session_id")
    endpoints = index("participants", ParticipantRecord, "participant_id")
    streams = index("media_streams", MediaStreamRecord, "stream_id")
    roster = {u["user_id"] for u in users}
    projection = {row["session_id"]: row for row in sessions}
    if len(roster) != len(users):
        raise ValueError("Duplicate roster ID")
    if projection.keys() != attempts.keys() or len(sessions) != len(attempts):
        raise ValueError("sessions_v2 and attempt projection must have identical session IDs")
    conferences = set()
    for uid, s in attempts.items():
        for key in set(s.columns).intersection(FIELDS):
            if getattr(s, key) != projection[uid][key]:
                raise ValueError(f"Attempt projection differs for {uid}.{key}")
        answered = s.call_outcome == "answered"
        conference = s.session_kind != "two_party"
        if (s.caller_id not in roster or s.callee_id not in roster or s.caller_id == s.callee_id
                or not stamp(s.start_time) < stamp(s.end_time) or answered != (s.answer_time is not None)
                or conference != (s.conference_id is not None) or conference != (s.mcu_start_time is not None)):
            raise ValueError(f"Invalid session endpoints, times or nullable fields for {uid}")
        if answered and not s.start_time <= iso_utc(stamp(s.answer_time)) < s.end_time:
            raise ValueError(f"Invalid answer_time for {uid}")
        if conference:
            if (not answered or not s.conference_id.strip() or s.conference_id in conferences
                    or not s.answer_time <= iso_utc(stamp(s.mcu_start_time)) < s.end_time):
                raise ValueError(f"Invalid conference occurrence for {uid}")
            conferences.add(s.conference_id)
    identities = set()
    for p in endpoints.values():
        s = attempts.get(p.session_id)
        bridge = p.endpoint_kind == "MCU_BRIDGE"
        identity = (p.session_id, p.user_id)
        if (s is None or bridge != (p.user_id is None) or bridge != (p.session_role == "bridge")
                or (not bridge and p.user_id not in roster) or identity in identities
                or (bridge and s.mcu_start_time is None)):
            raise ValueError(f"Invalid participant identity for {p.participant_id}")
        identities.add(identity)
        previous = s.answer_time
        for i, interval in enumerate(p.attendance_intervals):
            left, right = interval["joined_at"], interval["left_at"]
            if (previous is None or interval["interval_index"] != i or previous > left or right > s.end_time
                    or stamp(left) >= stamp(right)):
                raise ValueError(f"Invalid attendance interval for {p.participant_id}")
            previous = right
        if bridge and p.attendance_intervals != [dict(interval_index=0, joined_at=s.mcu_start_time, left_at=s.end_time)]:
            raise ValueError(f"Invalid MCU attendance for {p.session_id}")
        for spurt in p.talk_spurts:
            i = spurt["interval_index"]
            if bridge or not p.can_send or not 0 <= i < len(p.attendance_intervals):
                raise ValueError(f"Invalid talk spurt interval reference for {p.participant_id}")
            interval = p.attendance_intervals[i]
            if not (interval["joined_at"] <= spurt["start_time"] and spurt["end_time"] <= interval["left_at"]
                    and stamp(spurt["start_time"]) < stamp(spurt["end_time"])):
                raise ValueError(f"Talk spurt outside attendance for {p.participant_id}")
    for uid, s in attempts.items():
        if ((uid, s.caller_id) not in identities or (uid, s.callee_id) not in identities
                or (s.mcu_start_time is not None and (uid, None) not in identities)):
            raise ValueError(f"Missing endpoint participant for {uid}")
    for r in streams.values():
        s = attempts.get(r.session_id)
        src, dst = endpoints.get(r.sender_participant_id), endpoints.get(r.receiver_participant_id)
        if (s is None or src is None or dst is None or src == dst or not src.can_send or not dst.can_receive
                or r.network_profile_id not in networks or stamp(r.start_time) >= stamp(r.end_time)
                or not s.start_time <= r.start_time < r.end_time <= s.end_time
                or r.ptime_ms <= 0 or r.clock_hz <= 0 or not 0 <= r.payload_type <= 127
                or not 0 <= r.ssrc < 2**32 or r.sent_packet_count < 0):
            raise ValueError(f"Invalid media stream {r.stream_id}")
        path = "mcu_uplink" if dst.endpoint_kind == "MCU_BRIDGE" else (
            "mcu_downlink" if src.endpoint_kind == "MCU_BRIDGE" else "direct")
        if r.path_kind != path or (r.phase == "early" and path != "direct"):
            raise ValueError(f"Invalid path_kind for {r.stream_id}")
        if r.phase == "early" and s.answer_time and r.end_time > s.answer_time:
            raise ValueError(f"Early media after answer for {r.stream_id}")
        if path == "direct" and s.mcu_start_time and r.end_time > s.mcu_start_time:
            raise ValueError(f"Direct media after MCU admission for {r.stream_id}")
        for p, i in ((src, r.sender_interval_index), (dst, r.receiver_interval_index)):
            if p.session_id != r.session_id or (i is None) != (r.phase == "early"):
                raise ValueError(f"Invalid stream endpoint or interval reference for {r.stream_id}")
            if i is not None:
                if not 0 <= i < len(p.attendance_intervals):
                    raise ValueError(f"Unknown attendance interval for {r.stream_id}")
                interval = p.attendance_intervals[i]
                if not interval["joined_at"] <= r.start_time < r.end_time <= interval["left_at"]:
                    raise ValueError(f"Stream outside attendance for {r.stream_id}")
        counters = (r.received_packet_count, r.network_lost_packet_count, r.late_discard_count, r.reordered_packet_count)
        if (any((v is not None) != traced or (v is not None and v < 0) for v in counters)
                or (r.receiver_jitter_ms is not None) != bool(r.received_packet_count)
                or (r.receiver_jitter_ticks is not None) != bool(r.received_packet_count)
                or (not traced and r.estimated_mos is not None)
                or (r.estimated_mos is None) != (r.mos_model_id is None)):
            raise ValueError(f"Invalid nullable quality fields for {r.stream_id}")
        if traced and (r.received_packet_count + r.network_lost_packet_count != r.sent_packet_count
                       or r.late_discard_count > r.received_packet_count
                       or r.reordered_packet_count > max(0, r.received_packet_count - 1)):
            raise ValueError(f"Receiver packet count mismatch for {r.stream_id}")
        if r.received_packet_count and (not 0 <= r.receiver_jitter_ticks < 2**32
                or r.receiver_jitter_ms != r.receiver_jitter_ticks * 1000 / r.clock_hz
                or (r.received_packet_count == 1 and r.receiver_jitter_ticks != 0)):
            raise ValueError(f"Inconsistent receiver jitter for {r.stream_id}")
    decision_ids = set()
    for row in tables["conference_decisions"]:
        if (not isinstance(row, dict) or not isinstance(row.get("session_id"), str)
                or row["session_id"] not in attempts or row["session_id"] in decision_ids):
            raise ValueError("Invalid conference decision session_id")
        if "conference_id" in row and row["conference_id"] != attempts[row["session_id"]].conference_id:
            raise ValueError("Invalid conference decision conference_id")
        decision_ids.add(row["session_id"])
    return {
        "sessions_v2": [item.export() for item in attempts.values()],
        "participants": [item.export() for item in endpoints.values()],
        "media_streams": [item.export() for item in streams.values()],
        "conference_decisions": tables["conference_decisions"],
    }
