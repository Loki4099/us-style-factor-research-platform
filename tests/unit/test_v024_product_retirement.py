from __future__ import annotations

import os
import stat
from pathlib import Path

from style_rotation.product.management import _remove_product_tree


def test_product_tree_cleanup_removes_read_only_directories(tmp_path: Path) -> None:
    root = tmp_path / ".retiring-fixture"
    nested = root / "version" / "model-states"
    nested.mkdir(parents=True)
    (root / "version" / "manifest.json").write_text("{}", encoding="utf-8")
    os.chmod(nested, stat.S_IREAD)

    _remove_product_tree(root)

    assert not root.exists()


def test_product_tree_cleanup_is_idempotent(tmp_path: Path) -> None:
    _remove_product_tree(tmp_path / "already-absent")
