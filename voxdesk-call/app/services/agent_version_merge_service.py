"""Conflict-preserving three-way merge of JSON agent configuration snapshots.

Mappings merge recursively. Arrays and scalars are atomic. A deletion differs
from JSON null. For a conflict, a strategy only changes the preview fallback;
the conflict remains until an explicit per-path human resolution is applied.
No function in this module writes a draft or publishes a version.
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from typing import Any, Mapping

MERGE_STRATEGIES: tuple[str, ...] = ("ours", "theirs", "manual")
_MISSING = object()


class MergeError(ValueError):
    """A merge cannot be attempted because an input is invalid."""


def _path(parts: tuple[str, ...]) -> str:
    # Backward compatible for ordinary keys, reversible for dots/percent/empty.
    return ".".join(p.replace("%", "%25").replace(".", "%2E") if p else "%EMPTY" for p in parts)


def _parts(path: str) -> tuple[str, ...]:
    return tuple("" if p == "%EMPTY" else p.replace("%2E", ".").replace("%25", "%") for p in path.split("."))


def _same(a: Any, b: Any) -> bool:
    if a is _MISSING or b is _MISSING:
        return a is b
    return json.dumps(a, sort_keys=True, allow_nan=False, ensure_ascii=False) == json.dumps(
        b, sort_keys=True, allow_nan=False, ensure_ascii=False
    )


def _document(value: Mapping[str, Any] | None) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise MergeError("snapshot must be an object")
    def check(item: Any) -> None:
        if isinstance(item, dict):
            if not all(isinstance(k, str) for k in item):
                raise MergeError("snapshot object keys must be strings")
            for v in item.values():
                check(v)
        elif isinstance(item, list):
            for v in item:
                check(v)
        elif item is not None and type(item) not in (str, int, float, bool):
            raise MergeError("snapshot must contain only JSON values")
    doc = dict(value)
    try:
        check(doc)
        json.dumps(doc, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        if isinstance(exc, MergeError):
            raise
        raise MergeError("snapshot must contain finite JSON values") from exc
    return doc


def _public(value: Any) -> Any:
    return None if value is _MISSING else copy.deepcopy(value)


@dataclass(frozen=True)
class MergeConflict:
    path: str
    base: Any = None
    ours: Any = None
    theirs: Any = None
    base_present: bool = True
    ours_present: bool = True
    theirs_present: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path, "base": copy.deepcopy(self.base),
            "ours": copy.deepcopy(self.ours), "theirs": copy.deepcopy(self.theirs),
            "base_present": self.base_present, "ours_present": self.ours_present,
            "theirs_present": self.theirs_present,
        }


@dataclass
class MergeResult:
    merged: dict[str, Any]
    conflicts: list[MergeConflict] = field(default_factory=list)
    auto_resolved: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.conflicts

    def as_dict(self) -> dict[str, Any]:
        return {"merged": copy.deepcopy(self.merged),
                "conflicts": [conflict.as_dict() for conflict in self.conflicts],
                "auto_resolved": list(self.auto_resolved), "clean": self.clean}


def merge_three_way(
    base: Mapping[str, Any] | None,
    ours: Mapping[str, Any] | None,
    theirs: Mapping[str, Any] | None,
    *, strategy: str = "ours",
) -> MergeResult:
    """Return a deterministic proposal; conflicts are never silently resolved."""
    if strategy not in MERGE_STRATEGIES:
        raise MergeError(f"strategy must be one of {list(MERGE_STRATEGIES)}")
    b, o, t = _document(base), _document(ours), _document(theirs)
    conflicts: list[MergeConflict] = []
    auto: list[str] = []

    def merge(bv: Any, ov: Any, tv: Any, parts: tuple[str, ...]) -> Any:
        if _same(ov, tv):
            if not _same(bv, ov) and parts:
                auto.append(_path(parts))
            return ov if ov is _MISSING else copy.deepcopy(ov)
        if _same(bv, ov):
            if parts:
                auto.append(_path(parts))
            return tv if tv is _MISSING else copy.deepcopy(tv)
        if _same(bv, tv):
            if parts:
                auto.append(_path(parts))
            return ov if ov is _MISSING else copy.deepcopy(ov)
        # Recurse only when all existing sides are objects: a parent delete or
        # replacement versus a child edit must be a parent-level conflict.
        if isinstance(ov, dict) and isinstance(tv, dict) and (isinstance(bv, dict) or bv is _MISSING):
            base_map = {} if bv is _MISSING else bv
            result: dict[str, Any] = {}
            for key in sorted(set(base_map) | set(ov) | set(tv)):
                value = merge(base_map.get(key, _MISSING), ov.get(key, _MISSING), tv.get(key, _MISSING), parts + (key,))
                if value is not _MISSING:
                    result[key] = value
            return result
        conflicts.append(MergeConflict(_path(parts), _public(bv), _public(ov), _public(tv),
                                       bv is not _MISSING, ov is not _MISSING, tv is not _MISSING))
        selected = ov if strategy == "ours" else tv if strategy == "theirs" else bv
        return selected if selected is _MISSING else copy.deepcopy(selected)

    merged = merge(b, o, t, ())
    return MergeResult(merged=merged, conflicts=conflicts, auto_resolved=auto)


def _assign(target: dict[str, Any], parts: tuple[str, ...], value: Any, present: bool) -> None:
    cursor = target
    for part in parts[:-1]:
        node = cursor.get(part)
        if not isinstance(node, dict):
            node = {}
            cursor[part] = node
        cursor = node
    if present:
        cursor[parts[-1]] = copy.deepcopy(value)
    else:
        cursor.pop(parts[-1], None)


def apply_resolutions(result: MergeResult, resolutions: Mapping[str, str]) -> MergeResult:
    """Apply explicit choices; unrecognised paths and choices do not resolve."""
    merged = copy.deepcopy(result.merged)
    remaining: list[MergeConflict] = []
    for conflict in result.conflicts:
        choice = str(resolutions.get(conflict.path, "")).strip().lower()
        if choice == "ours":
            _assign(merged, _parts(conflict.path), conflict.ours, conflict.ours_present)
        elif choice == "theirs":
            _assign(merged, _parts(conflict.path), conflict.theirs, conflict.theirs_present)
        else:
            remaining.append(conflict)
    return MergeResult(merged=merged, conflicts=remaining, auto_resolved=list(result.auto_resolved))


def merge_snapshots(*, base_snapshot: Mapping[str, Any], ours_snapshot: Mapping[str, Any],
                    theirs_snapshot: Mapping[str, Any], strategy: str = "ours") -> dict[str, Any]:
    """Preview config and flow separately; ``document`` disambiguates their paths."""
    results = {}
    for section in ("config", "flow"):
        results[section] = merge_three_way(base_snapshot.get(section), ours_snapshot.get(section),
                                           theirs_snapshot.get(section), strategy=strategy)
    conflicts = []
    for section in ("config", "flow"):
        for conflict in results[section].conflicts:
            record = conflict.as_dict()
            record["document"] = section
            if section == "flow":
                record["path"] = "flow." + record["path"]
            conflicts.append(record)
    return {"merged": {section: results[section].merged for section in results},
            "conflicts": conflicts, "clean": all(r.clean for r in results.values())}
