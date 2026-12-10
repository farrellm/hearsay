"""HTTP client for the worker (design.md §5.1), through the SSH tunnel's forwarded port."""

import json
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from typing import Any

import httpx2

from hearsay.errors import HearsayError
from hearsay_worker.spec import (
    JobInfo,
    LlmAnswer,
    LlmLoad,
    LlmRequest,
    LlmState,
    TranscribeRequest,
    Transcript,
    WorkerState,
)


class WorkerError(HearsayError):
    pass


class WorkerUnreachableError(WorkerError):
    """No answer through the tunnel (dropped, or closed by a reconnect): the worker may be fine."""


class WorkerClient:
    def __init__(self, base_url: str, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._http = httpx2.AsyncClient(
            base_url=base_url,
            transport=transport,
            timeout=httpx2.Timeout(30, read=120),
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    @contextmanager
    def _errors(self, what: str) -> Iterator[None]:
        if self._http.is_closed:
            raise WorkerUnreachableError(f"{what}: the connection was closed")
        try:
            yield
        except httpx2.TransportError as e:
            raise WorkerUnreachableError(f"{what}: {e!r}") from e
        except httpx2.HTTPError as e:
            raise WorkerError(f"{what}: {e!r}") from e

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx2.Response:
        with self._errors(f"{method} {path}"):
            resp = await self._http.request(method, path, **kwargs)
        if resp.status_code >= 400:
            raise WorkerError(f"{method} {path}: HTTP {resp.status_code} {resp.text[:300]}")
        return resp

    async def health(self, timeout: float = 10) -> dict[str, Any]:
        result: dict[str, Any] = (await self._request("GET", "/health", timeout=timeout)).json()
        return result

    async def state(self) -> WorkerState:
        resp = await self._request("GET", "/state")
        return WorkerState.model_validate_json(resp.content)

    async def transcribe(self, request: TranscribeRequest) -> JobInfo:
        resp = await self._request("POST", "/transcribe", json=request.model_dump())
        return JobInfo.model_validate_json(resp.content)

    async def job(self, job_id: str) -> JobInfo:
        return JobInfo.model_validate_json((await self._request("GET", f"/jobs/{job_id}")).content)

    async def events(self, job_id: str) -> AsyncIterator[dict[str, Any]]:
        """The job's events, replayed from its start, until it is done or failed."""
        timeout = httpx2.Timeout(30, read=None)  # a long stage can be quiet for a while
        with self._errors(f"events {job_id}"):
            async with self._http.sse(f"/jobs/{job_id}/events", timeout=timeout) as source:
                if source.response.status_code >= 400:
                    await source.response.aread()
                    raise WorkerError(
                        f"events {job_id}: HTTP {source.response.status_code}"
                        f" {source.response.text[:300]}"
                    )
                async for sse in source:
                    if sse.data:
                        yield json.loads(sse.data)

    async def result(self, job_id: str) -> Transcript:
        resp = await self._request(
            "GET", f"/jobs/{job_id}/result", timeout=httpx2.Timeout(30, read=300)
        )
        return Transcript.model_validate_json(resp.content)

    async def ack(self, job_id: str) -> None:
        """Done with the job: the worker deletes its result and its audio."""
        with self._errors(f"DELETE /jobs/{job_id}"):
            resp = await self._http.delete(f"/jobs/{job_id}")
        if resp.status_code >= 400 and resp.status_code != 404:  # 404: already gone
            raise WorkerError(f"DELETE /jobs/{job_id}: HTTP {resp.status_code} {resp.text[:300]}")

    async def llm_load(self, request: LlmLoad) -> LlmState:
        """Start loading the local LLM (design.md §6.3); poll `llm_state` until it's ready."""
        resp = await self._request("POST", "/llm", json=request.model_dump())
        return LlmState.model_validate_json(resp.content)

    async def llm_state(self) -> LlmState:
        return LlmState.model_validate_json((await self._request("GET", "/llm")).content)

    async def llm_extract(self, request: LlmRequest) -> LlmAnswer:
        resp = await self._request(
            "POST",
            "/llm/extract",
            json=request.model_dump(by_alias=True),
            timeout=httpx2.Timeout(30, read=1000),  # a long transcript on a mid-size model
        )
        return LlmAnswer.model_validate_json(resp.content)

    async def shutdown(self) -> None:
        await self._request("POST", "/shutdown", timeout=30)
