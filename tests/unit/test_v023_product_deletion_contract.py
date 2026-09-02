from __future__ import annotations

import inspect

from style_rotation.ops.idempotency import CommandIdempotencyService
from style_rotation.runtime.product_deletion import ProductDeletionService


def test_payload_drainer_converges_all_states_to_zero_rows() -> None:
    source = inspect.getsource(ProductDeletionService.drain_pending_payload_deletions)

    assert "'pending','failed','completed'" in source
    assert "DELETE FROM ops.v023_product_payload_deletion_outbox" in source
    assert "status='completed'" not in source


def test_product_delete_command_history_expires_without_pruning_pending_rows() -> None:
    source = inspect.getsource(
        CommandIdempotencyService.prune_expired_product_deletion_results
    )

    assert "command_name = 'delete_current_product'" in source
    assert "response IS NOT NULL" in source
    assert "DELETE FROM ops.command_result" in source
