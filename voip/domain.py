from dataclasses import dataclass, fields
from datetime import timezone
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
