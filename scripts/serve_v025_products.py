"""Serve existing and new products together in the isolated v0.25 candidate."""

from v025_candidate_runtime import compose


def application():
    app, _, _, _ = compose()
    # compose validates current DB/schema and exact historical evidence independently.
    return app


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(application(), host="127.0.0.1", port=18525)
