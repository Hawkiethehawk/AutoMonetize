"""Registry for pluggable Tools Engine version compilers (V3/V4/V5 + V6+ extension)."""

from __future__ import annotations

from aumo.core.errors import ValidationBlockedError
from aumo.tools_engine.compilers.base import ToolsCompiler
from aumo.tools_engine.compilers.v3 import ToolsV3Compiler
from aumo.tools_engine.compilers.v4 import ToolsV4Compiler
from aumo.tools_engine.compilers.v5 import ToolsV5Compiler


class ToolsCompilerRegistry:
    """Version-indexed compiler registry extensible without touching core engine code."""

    def __init__(self) -> None:
        self._compilers: dict[int, ToolsCompiler] = {}

    def register(self, compiler: ToolsCompiler) -> None:
        self._compilers[compiler.version] = compiler

    def get(self, version: int) -> ToolsCompiler:
        comp = self._compilers.get(version)
        if comp is None:
            raise ValidationBlockedError(
                f"No Tools Engine compiler registered for config_version={version}",
                details={"supported_versions": sorted(self._compilers)},
            )
        return comp

    def supported_versions(self) -> list[int]:
        return sorted(self._compilers)


def build_default_tools_registry() -> ToolsCompilerRegistry:
    registry = ToolsCompilerRegistry()
    registry.register(ToolsV3Compiler())
    registry.register(ToolsV4Compiler())
    registry.register(ToolsV5Compiler())
    return registry
