"""Shared snapshot, ID, and time helpers."""
import copy
from datetime import datetime, timezone
from uuid import uuid4

def snapshot(value):
    return copy.deepcopy(value)


def new_id(prefix="evt"):
    return f"{prefix}_{uuid4().hex[:12]}"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
