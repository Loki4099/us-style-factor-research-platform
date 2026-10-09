"""Evaluate existing factor warm-up rules on proposed entry dates, without activating them."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from style_rotation.data.calendar import XNYSCalendarGenerator
from style_rotation.experiment.framework_runtime import factor_ready_subjects
from style_rotation.factor.library_catalog import load_factor_registry


def main():
    reports = Path(__file__).resolve().parents[1] / "reports/v0.30/p1"
    changes = json.loads((reports / "membership-corrections-20260930.json").read_bytes())
    tail = json.loads((reports / "research-tail-preflight-20260930.json").read_bytes())
    target = date.fromisoformat(tail["target"])
    additions = [e for e in changes["events"] if e["event"]["action"] == "addition"]
    assets = {a["security_sid"]: a for a in tail["assets"]}
    states = [
        SimpleNamespace(
            security_sid=e["candidate_security_sid"],
            effective_from=date.fromisoformat(e["event"]["effective_date"]),
            effective_to=None,
            population_available=not assets[e["candidate_security_sid"]]["missing_sessions"],
        )
        for e in additions
    ]
    inputs = SimpleNamespace(context=SimpleNamespace(security_asset_states=states))
    days = [
        s.session_date
        for s in XNYSCalendarGenerator()
        .generate(min(s.effective_from for s in states) - timedelta(days=1), target)
        .sessions
    ]
    horizons = sorted(
        {f.history.input_history_sessions for f in load_factor_registry().definitions}
    )
    readiness = {h: factor_ready_subjects(inputs, days, h)[target] for h in horizons}
    rows = [
        dict(
            symbol=e["event"]["symbol"],
            effective_from=s.effective_from,
            consecutive_eligible_sessions=sum(d >= s.effective_from for d in days)
            if s.population_available
            else 0,
            ready_history_lengths=[h for h in horizons if str(s.security_sid) in readiness[h]],
            pending_history_lengths=[
                h for h in horizons if str(s.security_sid) not in readiness[h]
            ],
        )
        for e, s in zip(additions, states, strict=True)
    ]
    report = dict(
        checked_at=datetime.now(UTC),
        through=target,
        assets=rows,
        policy="existing_factor_ready_subjects_consecutive_eligibility",
        conditional_on_proposed_membership_admission=True,
        pre_entry_history_does_not_bypass_member_warmup=True,
        individual_warmup_is_not_a_pool_publication_blocker=True,
        activated=False,
    )
    (reports / "member-entry-readiness-20260930.json").write_text(
        json.dumps(report, default=str, indent=2), encoding="utf-8"
    )
    print(json.dumps(rows, default=str))


if __name__ == "__main__":
    main()
