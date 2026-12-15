"""Safe JSON serialization for Python and NXOpen objects (Python 3.8+ stdlib only)."""

from __future__ import annotations

import base64
import math
from typing import Any, Dict, List, Set

DEFAULT_MAX_DEPTH = 4
DEFAULT_MAX_ITEMS = 200
DEFAULT_MAX_STR = 8000


def _safe_getattr(obj: Any, name: str, default: Any = None) -> Any:
    try:
        return getattr(obj, name)
    except Exception:
        return default


def _type_label(obj: Any) -> str:
    cls = type(obj)
    mod = getattr(cls, "__module__", "")
    qual = getattr(cls, "__qualname__", cls.__name__)
    if mod and mod not in ("builtins", "__builtin__"):
        return "{}.{}".format(mod, qual)
    return qual


def _truncate_str(value: str, max_len: int) -> str:
    if len(value) <= max_len:
        return value
    return value[:max_len] + "... [truncated {} chars]".format(len(value) - max_len)


def serialize_value(
    obj: Any,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_items: int = DEFAULT_MAX_ITEMS,
    max_str: int = DEFAULT_MAX_STR,
    _depth: int = 0,
    _seen: Set[int] = None,
) -> Any:
    """Convert an arbitrary Python or NXOpen object into JSON-serializable data."""
    if _seen is None:
        _seen = set()

    if obj is None or isinstance(obj, bool):
        return obj

    if isinstance(obj, int):
        return obj

    if isinstance(obj, float):
        if math.isnan(obj):
            return "NaN"
        if math.isinf(obj):
            return "Infinity" if obj > 0 else "-Infinity"
        return obj

    if isinstance(obj, str):
        return _truncate_str(obj, max_str)

    if isinstance(obj, (bytes, bytearray)):
        if len(obj) <= 1024:
            return {
                "__type__": type(obj).__name__,
                "length": len(obj),
                "base64": base64.b64encode(bytes(obj)).decode("ascii"),
            }
        return {
            "__type__": type(obj).__name__,
            "length": len(obj),
            "preview_base64": base64.b64encode(bytes(obj[:256])).decode("ascii"),
        }

    obj_id = id(obj)
    if obj_id in _seen:
        return {"__circular__": _type_label(obj)}

    if _depth >= max_depth:
        return _truncate_str(repr(obj), 500)

    # NXOpen Point3d / Vector3d / Point2d
    if all(hasattr(obj, attr) for attr in ("X", "Y", "Z")):
        x = _safe_getattr(obj, "X")
        y = _safe_getattr(obj, "Y")
        z = _safe_getattr(obj, "Z")
        if isinstance(x, (int, float)) and isinstance(y, (int, float)) and isinstance(z, (int, float)):
            return {
                "__type__": _type_label(obj),
                "x": x,
                "y": y,
                "z": z,
            }

    # NXOpen Matrix3x3
    if all(hasattr(obj, attr) for attr in ("Xx", "Xy", "Xz", "Yx", "Yy", "Yz", "Zx", "Zy", "Zz")):
        return {
            "__type__": _type_label(obj),
            "rows": [
                [_safe_getattr(obj, "Xx"), _safe_getattr(obj, "Xy"), _safe_getattr(obj, "Xz")],
                [_safe_getattr(obj, "Yx"), _safe_getattr(obj, "Yy"), _safe_getattr(obj, "Yz")],
                [_safe_getattr(obj, "Zx"), _safe_getattr(obj, "Zy"), _safe_getattr(obj, "Zz")],
            ],
        }

    # NXOpen TaggedObject / NXObject (check before generic iterable)
    tag = _safe_getattr(obj, "Tag")
    if isinstance(tag, int) and not isinstance(tag, bool):
        info: Dict[str, Any] = {
            "__type__": _type_label(obj),
            "tag": tag,
        }
        name = _safe_getattr(obj, "Name")
        if isinstance(name, str) and name:
            info["name"] = name
        jid = _safe_getattr(obj, "JournalIdentifier")
        if isinstance(jid, str) and jid:
            info["journal_id"] = jid
        leaf = _safe_getattr(obj, "Leaf")
        if isinstance(leaf, str) and leaf:
            info["leaf"] = leaf
        full_path = _safe_getattr(obj, "FullPath")
        if isinstance(full_path, str) and full_path:
            info["full_path"] = full_path
        return info

    # Dict
    if isinstance(obj, dict):
        _seen.add(obj_id)
        try:
            out: Dict[str, Any] = {}
            for idx, (k, v) in enumerate(obj.items()):
                if idx >= max_items:
                    out["__truncated__"] = "{} more keys".format(len(obj) - max_items)
                    break
                out[str(k)] = serialize_value(v, max_depth, max_items, max_str, _depth + 1, _seen)
            return out
        finally:
            _seen.discard(obj_id)

    # Standard sequences / sets
    if isinstance(obj, (list, tuple, set, frozenset)):
        _seen.add(obj_id)
        try:
            items: List[Any] = []
            for idx, item in enumerate(obj):
                if idx >= max_items:
                    items.append({"__truncated__": "{} more items".format(len(obj) - max_items)})
                    break
                items.append(serialize_value(item, max_depth, max_items, max_str, _depth + 1, _seen))
            return items
        finally:
            _seen.discard(obj_id)

    # Fallback: safe repr
    try:
        return _truncate_str(repr(obj), max_str)
    except Exception:
        return "<{}>".format(_type_label(obj))
