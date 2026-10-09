"""Official event facts consumed by the single CN canonical cleaner.

These are source facts (current-share amounts and exact split ratios), not
exceptions in asset adoption or in experiment/product computation.
"""

import numpy as np
import pandas as pd

from style_rotation.core.canonical import sha256_hexdigest

POLICY = "cn_official_actions.v1"
EVENTS = (
    dict(
        listing="33f2ad61-d764-55b4-adc7-947398224ba3",
        kind="split",
        session="2020-08-17",
        value=5.0,
        published="2020-08-05",
        url="https://www.sse.com.cn/disclosure/fund/announcement/c/2020-08-05/510230_20200805_1.pdf",
    ),
    dict(
        listing="9a49e54c-7822-50f4-ae37-9c35abfcc3bb",
        kind="split",
        session="2021-03-11",
        value=9.795073139,
        published="2021-03-11",
        url="https://www.cmfchina.com/fundarticle/20250328/20014746680555.pdf",
    ),
    dict(
        listing="33f2ad61-d764-55b4-adc7-947398224ba3",
        kind="cash_dividend",
        session="2025-06-24",
        value=0.0668,
        published="2025-06-19",
        url="https://static.cninfo.com.cn/finalpage/2025-06-19/1223912139.PDF",
    ),
)


def correct_canonical_actions(frame, *, events=EVENTS):
    """Normalize all reviewed events by the same coordinate conversion.

    Source prices and cash must refer to the same share. Exact issuer split
    ratios take precedence over ratios inferred from rounded provider NAVs.
    The caller supplies full source history before selecting the publish window.
    """
    result = frame.copy()
    changed = False
    used = []
    days = pd.to_datetime(result.session_date)
    for event in sorted(events, key=lambda x: (x["session"], x["kind"])):
        member = result.listing_sid.astype(str).eq(event["listing"])
        mask = member & days.eq(pd.Timestamp(event["session"]))
        if not mask.any():
            continue
        if mask.sum() != 1:
            raise ValueError("official_action_duplicate_session")
        used.append(event)
        if event["kind"] == "split":
            observed = float(result.loc[mask, "split_ratio"].iloc[0])
            if not np.isfinite(observed) or observed <= 0:
                raise ValueError("official_split_missing_provider_coordinate")
            ratio = event["value"] / observed
            if ratio != 1.0:
                affected = member & days.ge(pd.Timestamp(event["session"]))
                for field in ("open", "high", "low", "close"):
                    result.loc[affected, field + "_provider_split_normalized"] *= ratio
                result.loc[affected, "volume_provider_split_normalized"] /= ratio
                result.loc[mask, "split_ratio"] = event["value"]
                changed = True
        elif event["kind"] in ("cash_dividend", "capital_gain_distribution"):
            scale = float(
                (
                    result.loc[mask, "close_provider_split_normalized"]
                    / result.loc[mask, "close_as_traded"]
                ).iloc[0]
            )
            amount = event["value"] * scale
            if abs(float(result.loc[mask, event["kind"]].iloc[0]) - amount) > 5.1e-12:
                result.loc[mask, event["kind"]] = amount
                changed = True
        else:
            raise ValueError("unsupported_official_action_kind")
    if used:
        # Provenance is stable whether the vendor later corrects its own series.
        result["source_row_fingerprint"] = [
            sha256_hexdigest(dict(source=str(x), policy=POLICY, events=used))
            for x in result.source_row_fingerprint
        ]
    return result, changed
