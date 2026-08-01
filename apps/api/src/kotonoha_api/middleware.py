from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class RequestBodyTooLargeError(Exception):
    pass


class UploadBodyLimitMiddleware:
    """Bound multipart request bytes, including chunked requests and form overhead."""

    def __init__(self, app: ASGIApp, *, api_prefix: str, upload_max_bytes: int) -> None:
        self.app = app
        self.upload_path_prefix = f"{api_prefix}/projects/"
        self.upload_path_suffix = "/documents"
        self.request_max_bytes = upload_max_bytes + 1024 * 1024

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not self._is_upload(scope):
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        content_length = headers.get(b"content-length")
        if content_length is not None:
            try:
                declared_bytes = int(content_length)
            except ValueError:
                await self._reject(scope, receive, send)
                return
            if declared_bytes > self.request_max_bytes:
                await self._reject(scope, receive, send)
                return

        received_bytes = 0

        async def limited_receive() -> Message:
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                received_bytes += len(message.get("body", b""))
                if received_bytes > self.request_max_bytes:
                    raise RequestBodyTooLargeError
            return message

        try:
            await self.app(scope, limited_receive, send)
        except RequestBodyTooLargeError:
            await self._reject(scope, receive, send)

    def _is_upload(self, scope: Scope) -> bool:
        path = str(scope.get("path", ""))
        return (
            scope.get("type") == "http"
            and scope.get("method") == "POST"
            and path.startswith(self.upload_path_prefix)
            and path.endswith(self.upload_path_suffix)
        )

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse(
            status_code=413,
            content={
                "detail": {
                    "code": "upload_too_large",
                    "message": "upload request exceeds the configured size limit",
                }
            },
        )
        await response(scope, receive, send)
