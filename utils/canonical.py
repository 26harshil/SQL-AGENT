from __future__ import annotations

import base64
import hashlib
import json
import math
import struct
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID


def canonicalize_value(val: Any) -> Any:
    """
    Deterministic typed normalization for canonical JSON hashing.
    Prevents collisions between int/bool/float/Decimal/str/None and rejects
    non-finite floats/Decimals and non-string dictionary keys at all depths.
    """
    if val is None:
        return None
    if isinstance(val, bool):
        return {"__t": "bool", "v": val}
    if isinstance(val, int):
        return {"__t": "int", "v": val}
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            raise ValueError("Non-finite float values are not allowed in canonical serialization")
        if val == 0.0:
            val = 0.0  # normalize -0.0 -> 0.0
        return {"__t": "float", "v": format(val, ".17g")}
    if isinstance(val, Decimal):
        if not val.is_finite():
            raise ValueError("Non-finite Decimal values are not allowed in canonical serialization")
        norm = val.normalize()
        v_str = "0" if norm == 0 else format(norm, "f")
        return {"__t": "decimal", "v": v_str}
    if isinstance(val, str):
        return {"__t": "str", "v": val}
    if isinstance(val, (bytes, bytearray, memoryview)):
        return {"__t": "bytes", "b64": base64.b64encode(bytes(val)).decode("ascii")}
    if isinstance(val, datetime):
        if val.tzinfo is not None:
            return {"__t": "dt_utc", "v": val.astimezone(timezone.utc).isoformat()}
        return {"__t": "dt_naive", "v": val.isoformat()}
    if isinstance(val, date):
        return {"__t": "date", "v": val.isoformat()}
    if isinstance(val, time):
        return {"__t": "time", "v": val.isoformat()}
    if isinstance(val, UUID):
        return {"__t": "uuid", "v": str(val).lower()}
    if isinstance(val, dict):
        out: dict[str, Any] = {}
        for k in sorted(val.keys(), key=lambda x: (type(x).__name__, str(x))):
            if not isinstance(k, str):
                raise TypeError(f"All dictionary keys must be strings in canonical serialization; got {type(k).__name__}")
            out[k] = canonicalize_value(val[k])
        return {"__t": "dict", "v": out}
    if isinstance(val, list):
        return {"__t": "list", "v": [canonicalize_value(x) for x in val]}
    if isinstance(val, tuple):
        return {"__t": "tuple", "v": [canonicalize_value(x) for x in val]}
    raise TypeError(f"Unsupported type for canonical serialization: {type(val).__name__}")


def canonical_json(payload: Any) -> str:
    """Serialize payload into deterministic canonical JSON string."""
    normalized = canonicalize_value(payload)
    return json.dumps(
        normalized,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def canonical_sha256(payload: Any) -> str:
    """Compute SHA-256 hex digest over canonical JSON representation."""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def derive_advisory_lock_keys(idempotency_key: str) -> tuple[int, int]:
    """
    Deterministically map idempotency_key to two signed 32-bit PostgreSQL
    advisory lock integers using big-endian unpacking of SHA-256[:8].
    """
    digest = hashlib.sha256(idempotency_key.encode("utf-8")).digest()[:8]
    lock_hi, lock_lo = struct.unpack(">ii", digest)
    return lock_hi, lock_lo
