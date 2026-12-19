"""FastAPI entrypoint for the Alcovia assistant tool service."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.models import ToolResponse
from app.store import DEFAULT_ACTIONS_LOG_PATH, DEFAULT_DATA_DIR, DataStore


def create_app(
    data_dir: Path | str = DEFAULT_DATA_DIR,
    actions_log_path: Path | str = DEFAULT_ACTIONS_LOG_PATH,
) -> FastAPI:
    """Create a FastAPI app backed by an isolated DataStore instance."""
    application = FastAPI(
        title="Alcovia Assistant Tool Service",
        version="0.1.0",
    )
    application.state.store = DataStore(
        data_dir=data_dir,
        actions_log_path=actions_log_path,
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

    return application


app = create_app()
