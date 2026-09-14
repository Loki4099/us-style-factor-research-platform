"""Serve existing and new products together in the isolated v0.25 candidate."""

import json

from v025_candidate_runtime import ROOT, compose


def application():
    app, _, _, promoted = compose()
    daily = json.loads((ROOT / "reports/v0.25/deployment-daily.json").read_text("utf-8"))
    if daily["release_sha256"] != promoted["release_sha256"] or not daily.get(
        "restart_api_repeat_passed"
    ):
        raise ValueError("candidate_requires_current_daily_acceptance")
    return app


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(application(), host="127.0.0.1", port=18525)
