"""Structure-aware deep copies for the models, installed as their ``__deepcopy__``.

Every public operation deep-copies its input and returns the copy, which is what makes the
library immutable-ish. The generic ``copy.deepcopy`` walks every object reflectively and was
roughly half the time of a typical operation. These copies know the models' shape: each one
copies the containers a model owns and shares only values that cannot change (numbers,
strings, ids, enums, frozen events). The result is the same as ``copy.deepcopy`` — an old and a
new bracket share no mutable object — at about a tenth of the cost.

Two rules keep that true:

- **A field holding a mutable value must be copied here.** Add a field to a model, and if its
  value can be mutated (a list, a dict, a non-frozen dataclass), copy it in that model's
  ``__deepcopy__``. ``tests/test_copy.py`` sets every field and checks nothing is shared, so a
  forgotten field fails there rather than in production.
- **Caller scratch falls back to the real deep copy.** ``metadata`` and ``stats`` dicts are
  shallow-copied only when every key and value is an immutable scalar; anything nested goes
  through ``copy.deepcopy``, so a caller who stores a list in metadata is still safe.

``Event`` entries are shared between versions: they are frozen and nothing mutates one after it
is appended (the log is append-only). ``config`` is small and holds arbitrary values, so it
always takes the real deep copy.
"""

from __future__ import annotations

import copy
from typing import Any, TypeVar
from uuid import UUID

__all__ = ["copy_flat", "copy_list", "copy_stats", "remember", "shallow"]

_IMMUTABLE = (int, float, str, bool, type(None), UUID)

T = TypeVar("T")


def shallow(obj: T) -> T:
    """``copy.copy`` for a plain dataclass, without its trip through the pickle protocol."""
    new = object.__new__(type(obj))
    new.__dict__.update(obj.__dict__)
    return new


def copy_flat(d: dict[Any, Any]) -> dict[Any, Any]:
    """Copy a dict of immutable scalars cheaply; anything nested takes the real deep copy."""
    if not d:
        return {}
    for k, v in d.items():
        if not isinstance(k, _IMMUTABLE) or not isinstance(v, _IMMUTABLE):
            return copy.deepcopy(d)
    return dict(d)


def copy_list(values: list[Any]) -> list[Any]:
    """Copy a list of immutable scalars cheaply; anything nested takes the real deep copy."""
    if not values:
        return []
    if all(isinstance(v, _IMMUTABLE) for v in values):
        return list(values)
    return copy.deepcopy(values)


def copy_stats(s: dict[str, dict[Any, float]]) -> dict[str, dict[Any, float]]:
    """Copy a ``{stat: {participant_id: value}}`` map."""
    if not s:
        return {}
    out: dict[str, dict[Any, float]] = {}
    for name, per_id in s.items():
        if type(per_id) is not dict:
            return copy.deepcopy(s)
        out[name] = copy_flat(per_id)
    return out


def remember(memo: dict[int, Any] | None, original: object, clone: T) -> T:
    """Record a clone in ``copy.deepcopy``'s memo, so aliasing elsewhere is preserved."""
    if memo is not None:
        memo[id(original)] = clone
    return clone
