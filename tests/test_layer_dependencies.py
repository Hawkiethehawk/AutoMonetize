"""AST-based unidirectional layer dependency guard.

Enforces the strict dependency hierarchy defined in docs/architecture-v2.md:
  Layer 0: core
  Layer 1: storage
  Layer 2: auth, intake
  Layer 3: platforms, tools_engine  (no cross-importing sibling platform adapters)
  Layer 4: templates
  Layer 5: engine, monety
  Layer 6: cli, api
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parent.parent / "src" / "aumo"

ALLOWED_DEPS: dict[str, set[str]] = {
    "core": set(),
    "storage": {"core"},
    "auth": {"core", "storage"},
    "intake": {"core", "storage"},
    "platforms": {"core", "auth", "storage"},
    "tools_engine": {"core", "auth", "storage"},
    "templates": {"core", "storage"},
    "engine": {"core", "storage", "auth", "intake", "platforms", "tools_engine", "templates"},
    "monety": {"core", "storage", "auth", "platforms"},
    "cli": {"core", "storage", "auth", "intake", "platforms", "tools_engine", "templates", "engine", "monety"},
    "api": {"core", "storage", "auth", "intake", "platforms", "tools_engine", "templates", "engine", "monety"},
}


def _imported_aumo_targets(py_file: Path) -> list[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    targets: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("aumo."):
                    targets.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            if node.module.startswith("aumo."):
                targets.append(node.module)
            elif node.module == "aumo":
                for alias in node.names:
                    targets.append(f"aumo.{alias.name}")
    return targets


def test_unidirectional_layer_dependencies() -> None:
    violations: list[str] = []
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        rel = py_file.relative_to(SRC_ROOT)
        parts = rel.parts
        if len(parts) < 2:
            continue
        src_layer = parts[0]
        if src_layer not in ALLOWED_DEPS:
            continue
        allowed = ALLOWED_DEPS[src_layer] | {src_layer}
        for target in _imported_aumo_targets(py_file):
            t_parts = target.split(".")
            if len(t_parts) < 2:
                continue
            dst_layer = t_parts[1]
            if dst_layer == "__version__":
                continue
            if dst_layer not in allowed:
                violations.append(f"{rel}: forbidden import {target!r} ({src_layer} -> {dst_layer})")
            # Enforce no sibling cross-imports inside platforms/aggregators & platforms/networks
            if (
                src_layer == "platforms"
                and dst_layer == "platforms"
                and len(parts) >= 3
                and parts[1] in {"aggregators", "networks"}
                and len(t_parts) >= 4
                and t_parts[2] in {"aggregators", "networks"}
            ):
                src_mod = Path(parts[2]).stem
                dst_mod = t_parts[3]
                if (parts[1], src_mod) != (t_parts[2], dst_mod):
                    violations.append(
                        f"{rel}: forbidden sibling platform import {target!r}"
                    )

    assert not violations, "Layer dependency violations found:\n" + "\n".join(violations)
