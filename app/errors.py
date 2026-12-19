"""Central error type for tool calls mapped uniformly to the JSON error envelope."""

from app.models import ErrorCode


class ToolCallError(Exception):
    """Domain or authorization failure converted to a structured ToolResponse."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code: ErrorCode = code
        self.message = message
