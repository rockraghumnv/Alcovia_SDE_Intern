"""Tool registry and unified dispatch pipeline."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from app.auth import CallerContext
from app.errors import ToolCallError
from app.store import DataStore

ToolHandler = Callable[[DataStore, CallerContext, Any], dict[str, Any]]


@dataclass(frozen=True)
class ToolSpec:
    """Definition of an exposed assistant tool."""

    name: str
    description: str
    args_model: type[BaseModel]
    handler: ToolHandler


class ToolRegistry:
    """Registry that validates tool arguments and dispatches calls uniformly."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"Duplicate tool registration: {spec.name}")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def list_specs(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def describe_tools(self) -> list[dict[str, Any]]:
        """Serialize registered tools with descriptions and JSON Schemas for LLM readers."""
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.args_model.model_json_schema(by_alias=True),
            }
            for spec in self._tools.values()
        ]

    def invoke(
        self,
        name: str,
        store: DataStore,
        caller: CallerContext,
        raw_args: dict[str, Any],
    ) -> dict[str, Any]:
        spec = self.get(name)
        if spec is None:
            raise ToolCallError("not_found", f"Unknown tool {name!r}.")

        try:
            parsed_args = spec.args_model.model_validate(raw_args)
        except ValidationError as exc:
            details = "; ".join(
                f"{'.'.join(str(part) for part in err['loc']) or 'args'}: {err['msg']}"
                for err in exc.errors()
            )
            raise ToolCallError("invalid_request", f"Invalid arguments: {details}") from exc

        return spec.handler(store, caller, parsed_args)
