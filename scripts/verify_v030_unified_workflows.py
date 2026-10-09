"""Targeted real-product workflow checks; never acquires data or publishes recommendations."""

import argparse
import json
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from style_rotation.data.consumer_channels import canonical_selection
from style_rotation.experiment.framework_session import FrameworkDraft, FrameworkSubmit
from style_rotation.runtime.application import compose_candidate


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--product", action="append", required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--debug-on-failure", action="store_true")
    parser.add_argument("--output", default="reports/v0.30/p1/unified-workflows-current.json")
    args = parser.parse_args()
    report = dict(
        started_at=datetime.now(UTC).isoformat(),
        acquisition_performed=False,
        recommendation_published=False,
        checks=[],
    )
    out = Path(args.output)
    app = compose_candidate(acquire_runtime_lease=False, auto_update=False, unified_inputs=True)
    with TestClient(app):
        sessions = app.state.framework_sessions
        for key in args.product:
            print("compile", key, flush=True)
            start = time.monotonic()
            item = dict(product=key, status="running")
            report["checks"].append(item)
            compiled, task = None, None
            actor = "phase1-targeted-workflow"
            try:
                binding = app.state.product_recommendations._binding(key)
                draft = FrameworkDraft(
                    selection=canonical_selection(binding.configuration["framework_selection"]),
                    maximum_signal_age_days=binding.configuration.get(
                        "maximum_signal_age_days", 10
                    ),
                )
                compiled = sessions.compile(draft, actor=actor)
                item.update(
                    start=str(compiled.start),
                    end=str(compiled.end),
                    history_start=str(compiled.history_start),
                    window_notes=compiled.window_notes,
                    compile_seconds=round(time.monotonic() - start, 2),
                )
                plan = sessions.plans[compiled.compiled_id]
                context = plan.resolved.investment
                item.update(
                    context_schema=context.identity_document()["schema"],
                    selected_members=len(context.available_security_sids),
                    priced_members=len(context.unified_valuation),
                    input_identity=context.run_context_id,
                )
                print(json.dumps(item, ensure_ascii=False), flush=True)
                if args.execute:
                    task = sessions.submit(
                        FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()),
                        actor=actor,
                    )
                    last = None
                    while task.status in {"queued", "running"}:
                        state = (task.status, task.stage, task.completed_units)
                        if state != last:
                            print(key, *state, flush=True)
                            last = state
                        time.sleep(1)
                        task = sessions.get(task.task_id, actor=actor)
                    item["task"] = task.model_dump(mode="json")
                    if task.status != "completed":
                        item["diagnostics"] = sessions.task_detail(
                            task.task_id, actor=actor
                        ).model_dump(mode="json")
                        print(
                            json.dumps(item["diagnostics"]["branch_failures"], ensure_ascii=False),
                            flush=True,
                        )
                        raise ValueError("targeted_workflow_" + task.status + ":" + str(task.error))
                    result = sessions.result(task.task_id, actor=actor)
                    item["paths"] = []
                    for path in result.paths:
                        evidence = sessions.evidence(task.task_id, path.result_id, actor=actor)
                        daily = evidence.daily_path
                        item["paths"].append(
                            dict(
                                cost_profile=path.cost_profile,
                                daily_rows=len(daily),
                                last_session=daily[-1]["session_date"],
                                trades=len(evidence.trades),
                                holdings=len(evidence.holdings),
                            )
                        )
                item["status"] = "passed"
            except Exception as error:
                item.update(status="failed", error=str(error), traceback=traceback.format_exc())
                print(item["traceback"], flush=True)
                if args.debug_on_failure:
                    out.write_text(
                        json.dumps(report, ensure_ascii=False, indent=2, default=str),
                        encoding="utf-8",
                    )
                    import code

                    code.interact(
                        banner="Validation failed; fixed inputs retained for diagnosis.",
                        local=locals(),
                    )
            finally:
                item["elapsed_seconds"] = round(time.monotonic() - start, 2)
                report["updated_at"] = datetime.now(UTC).isoformat()
                out.write_text(
                    json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
                )
                if task is not None and task.status not in {"queued", "running"}:
                    sessions.release(task.task_id, actor=actor)
                elif compiled is not None and task is None:
                    sessions.release_compilation(compiled.compiled_id, actor=actor)
    return int(any(c["status"] != "passed" for c in report["checks"]))


if __name__ == "__main__":
    raise SystemExit(main())
