"""FastAPI entrypoint for the Alcovia assistant tool service."""

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.auth import authenticate_caller
from app.errors import ToolCallError
from app.models import ToolRequest, ToolResponse
from app.store import DEFAULT_ACTIONS_LOG_PATH, DEFAULT_DATA_DIR, DataStore
from app.tools import ToolRegistry
from app.tools.action_tools import register_action_tools
from app.tools.faq_tools import register_faq_tools
from app.tools.read_tools import register_read_tools


def build_default_registry() -> ToolRegistry:
    """Create the tool registry with all implemented tools."""
    registry = ToolRegistry()
    register_read_tools(registry)
    register_faq_tools(registry)
    register_action_tools(registry)
    return registry


def _error_json(response: ToolResponse, status_code: int = 200) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=response.model_dump(exclude_none=True),
    )


def create_app(
    data_dir: Path | str = DEFAULT_DATA_DIR,
    actions_log_path: Path | str = DEFAULT_ACTIONS_LOG_PATH,
    registry: ToolRegistry | None = None,
) -> FastAPI:
    """Create a FastAPI app backed by an isolated DataStore and ToolRegistry."""
    application = FastAPI(
        title="Alcovia Assistant Tool Service",
        version="0.1.0",
    )
    application.state.store = DataStore(
        data_dir=data_dir,
        actions_log_path=actions_log_path,
    )
    application.state.registry = registry if registry is not None else build_default_registry()

    @application.exception_handler(ToolCallError)
    async def handle_tool_call_error(_request: Request, exc: ToolCallError) -> JSONResponse:
        return _error_json(ToolResponse.failure(exc.code, exc.message))

    @application.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details = "; ".join(
            f"{'.'.join(str(part) for part in err['loc']) or 'body'}: {err['msg']}"
            for err in exc.errors()
        )
        return _error_json(
            ToolResponse.failure("invalid_request", f"Malformed request: {details}"),
            status_code=400,
        )

    @application.get("/health")
    def health() -> dict[str, str]:
        store: DataStore = application.state.store
        return {
            "status": "ok",
            "now": store.meta.now.isoformat(),
            "timezone": store.meta.timezone,
        }

    @application.post("/reset")
    def reset() -> JSONResponse:
        store: DataStore = application.state.store
        store.reset()
        return JSONResponse(
            content=ToolResponse.success({"reset": True}).model_dump(exclude_none=True)
        )

    @application.post("/tools/{tool_name}")
    def call_tool(tool_name: str, payload: ToolRequest) -> JSONResponse:
        store: DataStore = application.state.store
        active_registry: ToolRegistry = application.state.registry

        if active_registry.get(tool_name) is None:
            raise ToolCallError("not_found", f"Unknown tool {tool_name!r}.")

        caller = authenticate_caller(store, payload.caller_id, payload.role)
        data = active_registry.invoke(tool_name, store, caller, payload.args)
        return JSONResponse(
            content=ToolResponse.success(data).model_dump(exclude_none=True)
        )

    return application


app = create_app()
