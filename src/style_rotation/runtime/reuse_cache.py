"""Bounded process-local reuse; values never escape the cache by mutable alias."""

import sys
from collections import OrderedDict
from collections.abc import MutableMapping
from copy import deepcopy
from dataclasses import fields, is_dataclass
from threading import RLock

import numpy as np
import pandas as pd


def retained_bytes(value, seen=None):
    seen = set() if seen is None else seen
    if id(value) in seen:
        return 0
    seen.add(id(value))
    if isinstance(value, pd.DataFrame):
        return int(value.memory_usage(index=True, deep=True).sum())
    if isinstance(value, np.ndarray):
        return int(value.nbytes) + (
            sum(sys.getsizeof(x) for x in value.flat) if value.dtype.hasobject else 0
        )
    size = sys.getsizeof(value)
    if is_dataclass(value) and not isinstance(value, type):
        return size + sum(retained_bytes(getattr(value, f.name), seen) for f in fields(value))
    if isinstance(value, dict):
        return size + sum(
            retained_bytes(k, seen) + retained_bytes(v, seen) for k, v in value.items()
        )
    if isinstance(value, (tuple, list, set, frozenset)):
        return size + sum(retained_bytes(x, seen) for x in value)
    return size


class ByteReuseCache:
    def __init__(self, maximum_bytes, maximum_entries=128):
        if maximum_bytes < 0 or maximum_entries < 1:
            raise ValueError("invalid_reuse_cache_budget")
        self.maximum_bytes = maximum_bytes
        self.maximum_entries = maximum_entries
        self.bytes = 0
        self.hits = self.misses = self.evictions = 0
        self._items = OrderedDict()
        self._lock = RLock()

    def get_or_compute(self, key, compute):
        # Serialize creation so concurrent identical requests do not train twice.
        with self._lock:
            if key in self._items:
                self.hits += 1
                value, _ = self._items[key]
                self._items.move_to_end(key)
                return deepcopy(value), True
            self.misses += 1
            value = compute()
            size = retained_bytes(value)
            if size <= self.maximum_bytes:
                while self._items and (
                    self.bytes + size > self.maximum_bytes
                    or len(self._items) >= self.maximum_entries
                ):
                    _, (_, old_size) = self._items.popitem(last=False)
                    self.bytes -= old_size
                    self.evictions += 1
                self._items[key] = (deepcopy(value), size)
                self.bytes += size
            return value, False


class ByteFrameCache(MutableMapping):
    """Private decoded-frame memo; callers must not expose its mutable values."""

    def __init__(self, maximum_bytes=64 * 1024**2):
        self.maximum_bytes = maximum_bytes
        self.bytes = 0
        self._items = OrderedDict()

    def __getitem__(self, key):
        value, _ = self._items[key]
        self._items.move_to_end(key)
        return value

    def __setitem__(self, key, value):
        if key in self._items:
            del self[key]
        size = retained_bytes(value)
        if size > self.maximum_bytes:
            return
        while self._items and self.bytes + size > self.maximum_bytes:
            del self[next(iter(self._items))]
        self._items[key] = (value, size)
        self.bytes += size

    def __delitem__(self, key):
        _, size = self._items.pop(key)
        self.bytes -= size

    def __iter__(self):
        return iter(self._items)

    def __len__(self):
        return len(self._items)
