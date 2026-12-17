import asyncio
import time
from typing import Any

import httpx


BASE_URL = "https://video.example.invalid"
POLL_INTERVAL_SECONDS = 3
POLL_TIMEOUT_SECONDS = 15 * 60


class VideoBridgeError(Exception):
    def __init__(self, status_code: int, message: str, error_type: str = "upstream_error"):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.error_type = error_type


class VideoBridgeClient:
    def __init__(self, token: str, transport: httpx.AsyncBaseTransport | None = None):
        self.token = token
        self._client = httpx.AsyncClient(
            base_url=BASE_URL,
            timeout=httpx.Timeout(60.0, connect=10.0),
            transport=transport,
        )

    async def __aenter__(self) -> "VideoBridgeClient":
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self._client.aclose()

    def _headers(self) -> dict[str, str]:
        return {"X-User-Token": self.token}

    def _safe_message(self, message: Any) -> str:
        text = str(message or "Upstream request failed")
        return text.replace(self.token, "[redacted]")

    async def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            response = await self._client.request(
                method,
                path,
                json=payload,
                headers=self._headers(),
            )
        except httpx.TimeoutException as exc:
            raise VideoBridgeError(504, "Upstream request timed out") from exc
        except httpx.RequestError as exc:
            raise VideoBridgeError(502, "Unable to reach upstream service") from exc

        if response.status_code >= 400:
            status = response.status_code if response.status_code < 500 else 502
            raise VideoBridgeError(status, f"Upstream returned HTTP {response.status_code}")

        try:
            result = response.json()
        except ValueError as exc:
            raise VideoBridgeError(502, "Upstream returned invalid JSON") from exc

        if not isinstance(result, dict) or result.get("code") != 200:
            message = result.get("message", "Upstream business error") if isinstance(result, dict) else "Upstream business error"
            raise VideoBridgeError(502, self._safe_message(message))

        data = result.get("data")
        if not isinstance(data, dict):
            raise VideoBridgeError(502, "Upstream response is missing task data")
        return data

    async def submit(self, path: str, payload: dict[str, Any]) -> str:
        data = await self._request("POST", path, payload)
        task_id = data.get("uniqId")
        if not task_id:
            raise VideoBridgeError(502, "Upstream response is missing uniqId")
        return str(task_id)

    async def get_task(self, task_id: str) -> dict[str, Any]:
        data = await self._request("GET", f"/api/tasks/{task_id}")
        if data.get("error"):
            data["error"] = self._safe_message(data["error"])
        return data

    async def poll_task(self, task_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + POLL_TIMEOUT_SECONDS
        while True:
            data = await self.get_task(task_id)
            try:
                step = int(data.get("step"))
            except (TypeError, ValueError) as exc:
                raise VideoBridgeError(502, "Upstream response has an invalid task step") from exc
            if step == 2:
                return data
            if step == 3:
                raise VideoBridgeError(502, self._safe_message(data.get("error") or "Upstream task failed"))
            if step not in (0, 1):
                raise VideoBridgeError(502, "Upstream response has an unknown task step")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise VideoBridgeError(504, "Upstream task timed out")
            await asyncio.sleep(min(POLL_INTERVAL_SECONDS, remaining))

    async def get_asset_url(self, asset_id: str) -> str:
        data = await self._request("GET", f"/api/user-assets/{asset_id}")
        url = data.get("url")
        if not url:
            raise VideoBridgeError(502, "Upstream response is missing asset URL")
        return str(url)

    async def download(self, url: str) -> bytes:
        # CDN downloads deliberately do not include the VideoBridge credential.
        try:
            response = await self._client.get(url)
            response.raise_for_status()
            return response.content
        except httpx.TimeoutException as exc:
            raise VideoBridgeError(504, "Audio download timed out") from exc
        except httpx.RequestError as exc:
            raise VideoBridgeError(502, "Unable to download upstream audio") from exc
        except httpx.HTTPStatusError as exc:
            raise VideoBridgeError(502, "Upstream audio download failed") from exc
