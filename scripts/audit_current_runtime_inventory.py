from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
from collections import deque
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON_ROOT = ROOT / "src" / "style_rotation"
FRONTEND_ROOT = ROOT / "frontend" / "src"
OUTPUT = ROOT / "reports" / "v0.24" / "wp3-current-runtime-inventory.v0.24.json"
RESEARCH_METHOD_REGISTRY = (
    ROOT / "v0.24" / "registries" / "research_methods.v0.24.0.json"
)

PYTHON_ENTRYPOINTS = {
    "api": "style_rotation.api.app",
    "cli": "style_rotation.cli.main",
}

TABLE_PATTERN = re.compile(
    r"\b(?:catalog|data|experiment|factor|lineage|ops|product|research|security|strategy)"
    r"\.[a-z][a-z0-9_]*\b"
)
API_PATH_PATTERN = re.compile(r"/api/v2/[A-Za-z0-9_{}:/.-]+")
ARTIFACT_TOKEN_PATTERN = re.compile(r"[A-Z][A-Z0-9_]*(?:ARTIFACT|PAYLOAD)[A-Z0-9_]*")

COMPATIBILITY_ADAPTERS: dict[str, dict[str, str]] = {}


def _module_name(path: Path) -> str:
    relative = path.relative_to(ROOT / "src").with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _python_modules() -> dict[str, Path]:
    return {_module_name(path): path for path in PYTHON_ROOT.rglob("*.py")}


def _resolve_from_import(current: str, node: ast.ImportFrom) -> str | None:
    if node.level == 0:
        return node.module
    package = current.split(".")[:-1]
    keep = len(package) - node.level + 1
    if keep < 0:
        return None
    prefix = package[:keep]
    if node.module:
        prefix.extend(node.module.split("."))
    return ".".join(prefix)


def _imports(module: str, tree: ast.AST, known: set[str]) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        candidates: list[str] = []
        if isinstance(node, ast.Import):
            candidates.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = _resolve_from_import(module, node)
            if base:
                candidates.append(base)
                candidates.extend(f"{base}.{alias.name}" for alias in node.names)
        for candidate in candidates:
            probe = candidate
            while probe.startswith("style_rotation"):
                if probe in known:
                    found.add(probe)
                    break
                if "." not in probe:
                    break
                probe = probe.rsplit(".", 1)[0]
    return found


def _closure(root: str, edges: dict[str, set[str]]) -> set[str]:
    visited: set[str] = set()
    pending = deque([root])
    while pending:
        module = pending.popleft()
        if module in visited or module not in edges:
            continue
        visited.add(module)
        pending.extend(sorted(edges[module] - visited))
    return visited


def _registry_dynamic_modules(known: set[str]) -> set[str]:
    """Resolve modules loaded from the frozen model adapter registry."""

    document = json.loads(RESEARCH_METHOD_REGISTRY.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for preset in document.get("training_presets", []):
        adapter_key = preset.get("semantics", {}).get("adapter_key")
        if not isinstance(adapter_key, str) or "." not in adapter_key:
            continue
        module, _, _class_name = adapter_key.rpartition(".")
        if module in known:
            modules.add(module)
    return modules


def _api_routes(tree: ast.AST) -> list[dict[str, object]]:
    routes: list[dict[str, object]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                continue
            if decorator.func.attr not in {"delete", "get", "patch", "post", "put"}:
                continue
            if not decorator.args or not isinstance(decorator.args[0], ast.Constant):
                continue
            path = decorator.args[0].value
            if not isinstance(path, str):
                continue
            calls = sorted(
                {
                    child.func.id
                    for child in ast.walk(node)
                    if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
                }
            )
            routes.append(
                {
                    "method": decorator.func.attr.upper(),
                    "path": path,
                    "handler": node.name,
                    "direct_call_symbols": calls,
                }
            )
    return sorted(routes, key=lambda item: (str(item["path"]), str(item["method"])))


def _relative_frontend_import(path: Path, specifier: str) -> Path | None:
    if not specifier.startswith("."):
        return None
    base = (path.parent / specifier).resolve()
    candidates = [
        base,
        *[base.with_suffix(suffix) for suffix in (".ts", ".tsx")],
        base / "index.ts",
        base / "index.tsx",
    ]
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def _frontend_inventory() -> dict[str, object]:
    files = sorted([*FRONTEND_ROOT.rglob("*.ts"), *FRONTEND_ROOT.rglob("*.tsx")])
    import_pattern = re.compile(r"(?:from\s+|import\s*\()(?P<quote>['\"])(?P<path>.+?)(?P=quote)")
    edges: dict[Path, set[Path]] = {}
    contents: dict[Path, str] = {}
    for path in files:
        text = path.read_text(encoding="utf-8")
        contents[path] = text
        edges[path] = {
            target
            for match in import_pattern.finditer(text)
            if (target := _relative_frontend_import(path, match.group("path"))) is not None
        }
    entry = FRONTEND_ROOT / "App.tsx"
    reachable: set[Path] = set()
    pending = deque([entry])
    while pending:
        path = pending.popleft()
        if path in reachable or path not in edges:
            continue
        reachable.add(path)
        pending.extend(edges[path] - reachable)
    app_text = contents[entry]
    routes = sorted(set(re.findall(r'<Route\s+(?:index\s+)?path="([^"]+)"', app_text)))
    endpoints = sorted(
        {
            match.group(0)
            for path in reachable
            for match in API_PATH_PATTERN.finditer(contents[path])
        }
    )
    return {
        "entrypoint": str(entry.relative_to(ROOT)).replace("\\", "/"),
        "routes": routes,
        "api_endpoint_literals": endpoints,
        "reachable_files": sorted(
            str(path.relative_to(ROOT)).replace("\\", "/") for path in reachable
        ),
        "unreachable_candidates": sorted(
            str(path.relative_to(ROOT)).replace("\\", "/") for path in set(files) - reachable
        ),
    }


def _artifact_inventory() -> dict[str, object]:
    artifact_root = ROOT / "artifacts"
    children: dict[str, dict[str, int]] = {}
    total_files = 0
    total_bytes = 0
    if artifact_root.is_dir():
        for path in artifact_root.rglob("*"):
            if not path.is_file():
                continue
            size = path.stat().st_size
            relative = path.relative_to(artifact_root)
            top = relative.parts[0]
            summary = children.setdefault(top, {"files": 0, "bytes": 0})
            summary["files"] += 1
            summary["bytes"] += size
            total_files += 1
            total_bytes += size
    return {
        "root": "artifacts",
        "files": total_files,
        "bytes": total_bytes,
        "children": [
            {"root": name, **summary}
            for name, summary in sorted(
                children.items(), key=lambda item: (-item[1]["bytes"], item[0])
            )
        ],
        "classification_note": (
            "Filesystem size is not reachability proof; DB/manifest closure is required "
            "before cleanup."
        ),
    }


def _source_tree_fingerprint() -> str:
    roots = (PYTHON_ROOT, FRONTEND_ROOT)
    paths = sorted(
        path
        for root in roots
        for path in root.rglob("*")
        if path.is_file() and path.suffix in {".py", ".ts", ".tsx", ".json"}
    )
    digest = hashlib.sha256()
    for path in paths:
        digest.update(str(path.relative_to(ROOT)).replace("\\", "/").encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _compatibility_inventory(
    *,
    reachable: set[str],
    modules: dict[str, Path],
    edges: dict[str, set[str]],
) -> list[dict[str, object]]:
    adapters: list[dict[str, object]] = []
    for module, policy in COMPATIBILITY_ADAPTERS.items():
        if module not in reachable:
            continue
        path = modules[module]
        callers = sorted(caller for caller, targets in edges.items() if module in targets)
        adapters.append(
            {
                "module": module,
                "source": str(path.relative_to(ROOT)).replace("\\", "/"),
                "callers": callers,
                "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                **policy,
            }
        )
    return adapters


def _build_inventory() -> dict[str, object]:
    modules = _python_modules()
    known = set(modules)
    trees: dict[str, ast.AST] = {}
    texts: dict[str, str] = {}
    edges: dict[str, set[str]] = {}
    for module, path in modules.items():
        text = path.read_text(encoding="utf-8")
        texts[module] = text
        tree = ast.parse(text, filename=str(path))
        trees[module] = tree
        edges[module] = _imports(module, tree, known)

    dynamic_modules = _registry_dynamic_modules(known)
    entrypoints: dict[str, object] = {}
    all_reachable: set[str] = set()
    for name, module in PYTHON_ENTRYPOINTS.items():
        reachable = _closure(module, edges)
        active_dynamic_modules: set[str] = set()
        if "style_rotation.model.runtime" in reachable:
            active_dynamic_modules = dynamic_modules
            for dynamic_module in active_dynamic_modules:
                reachable.update(_closure(dynamic_module, edges))
        all_reachable.update(reachable)
        entrypoints[name] = {
            "module": module,
            "source": str(modules[module].relative_to(ROOT)).replace("\\", "/"),
            "reachable_module_count": len(reachable),
            "reachable_modules": sorted(reachable),
            "registry_dynamic_modules": sorted(active_dynamic_modules),
            "database_tables": sorted(
                {table for item in reachable for table in TABLE_PATTERN.findall(texts[item])}
            ),
            "artifact_configuration_tokens": sorted(
                {
                    token
                    for item in reachable
                    for token in ARTIFACT_TOKEN_PATTERN.findall(texts[item])
                }
            ),
        }

    api_module = PYTHON_ENTRYPOINTS["api"]
    return {
        "schema": "migratory_bird.active-runtime-inventory.v0.24",
        "generated_at": datetime.now(UTC).isoformat(),
        "source_commit": _git_head(),
        "source_tree_fingerprint": _source_tree_fingerprint(),
        "scope": {
            "python_root": "src/style_rotation",
            "frontend_root": "frontend/src",
            "classification_note": (
                "Unreachable items are review candidates only; they are not proof of safe deletion."
            ),
        },
        "python": {
            "entrypoints": entrypoints,
            "api_routes": _api_routes(trees[api_module]),
            "reachable_modules": sorted(all_reachable),
            "unreachable_candidates": sorted(known - all_reachable),
            "import_edges": {module: sorted(edges[module]) for module in sorted(all_reachable)},
            "compatibility_adapters": _compatibility_inventory(
                reachable=all_reachable,
                modules=modules,
                edges=edges,
            ),
        },
        "frontend": _frontend_inventory(),
        "artifact_filesystem": _artifact_inventory(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit current runtime reachability")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args(argv)
    inventory = _build_inventory()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(inventory, ensure_ascii=False, indent=2) + "\n"
    payload = encoded.encode("utf-8")
    output.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    try:
        display_path = output.relative_to(ROOT)
    except ValueError:
        display_path = output
    print(f"wrote {display_path} sha256={digest}")
    return 0


def _git_head() -> str:
    # Git resolves worktree .git files, detached HEAD and packed refs consistently.
    return subprocess.check_output(
        ["git", "-c", f"safe.directory={ROOT.as_posix()}", "-C", str(ROOT),
         "rev-parse", "--verify", "HEAD"],
        text=True, encoding="ascii",
    ).strip()


if __name__ == "__main__":
    raise SystemExit(main())
