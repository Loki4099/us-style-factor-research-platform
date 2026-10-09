"""Versioned compact evidence identities; legacy canonical-json-v2 stays unchanged.

Each immutable record is a Merkle node. Repeated references reuse node digests,
not recursively expanded copies. No mutable mapping/list is accepted as evidence.
"""

import weakref
from collections import OrderedDict
from dataclasses import fields, is_dataclass
from functools import lru_cache
from threading import RLock

from style_rotation.core.canonical import sha256_hexdigest

SCHEMA = "migratory_bird.evidence_tree.v1"
_cache = OrderedDict()
_lock = RLock()


@lru_cache(maxsize=16384, typed=True)
def _scalar(value):
    return sha256_hexdigest({"schema": SCHEMA, "scalar": value})


def evidence_digest(value):
    if isinstance(value, tuple):
        return sha256_hexdigest(
            {"schema": SCHEMA, "tuple": tuple(evidence_digest(v) for v in value)}
        )
    if is_dataclass(value) and not isinstance(value, type):
        if not value.__dataclass_params__.frozen:
            raise TypeError("evidence_requires_frozen_record")
        key = id(value)
        with _lock:
            saved = _cache.get(key)
            if saved is not None and saved[0]() is value:
                _cache.move_to_end(key)
                return saved[1]
        digest = sha256_hexdigest(
            {
                "schema": SCHEMA,
                "record": type(value).__module__ + "." + type(value).__qualname__,
                "fields": tuple(
                    (f.name, evidence_digest(getattr(value, f.name))) for f in fields(value)
                ),
            }
        )

        def expired(ref):
            with _lock:
                if key in _cache and _cache[key][0] is ref:
                    del _cache[key]

        try:
            ref = weakref.ref(value, expired)
        except TypeError:
            return digest
        with _lock:
            _cache[key] = (ref, digest)
            while len(_cache) > 16384:
                _cache.popitem(last=False)
        return digest
    if isinstance(value, (dict, list, set, bytearray)):
        raise TypeError("evidence_requires_immutable_values")
    return _scalar(value)


def evidence_manifest(valuation, investment, catalog):
    return {
        "schema": SCHEMA,
        "valuation": evidence_digest(valuation),
        "investment": evidence_digest(investment),
        "catalog": evidence_digest(catalog),
    }


def compact_identity(base, valuation, investment, catalog):
    # Facts and qualified membership replace these compatibility publication IDs.
    # Retain all unmapped roles, source revisions and lifecycle evidence.
    replaced = {
        "asset_pool_revision_id",
        "asset_pool_release_fingerprint",
        "quality_gate_id",
        "membership_revision_id",
        "data_binding_set_id",
    }
    identity = {k: v for k, v in base.items() if k not in replaced}
    identity["dataset_bindings"] = tuple(
        b for b in base["dataset_bindings"] if b["dataset_role"] != "valuation_market"
    )
    return {
        **identity,
        "schema": (
            "migratory_bird.resolved_run_context.v8"
            if base.get("dependency_policy")
            else "migratory_bird.resolved_run_context.v7"
        ),
        "unified_evidence": evidence_manifest(valuation, investment, catalog),
    }
