"""Export the explicitly composed candidate API, without starting a service or database."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from fastapi import FastAPI

from style_rotation.api.product_timing import product_timing_router
from style_rotation.product.timing_service import ProductTimingService


def export() -> None:
    app = FastAPI(title="MigratoryBird candidate timing API", version="0.25.0")
    # OpenAPI only introspects endpoint annotations; no endpoint is invoked here.
    app.include_router(
        product_timing_router(
            cast(ProductTimingService, None),
            require_read=lambda: None,
            require_write=lambda: None,
        )
    )
    target = Path(__file__).resolve().parents[1] / "frontend/src/api/timing.openapi.generated.json"
    target.write_text(
        json.dumps(app.openapi(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    export()
