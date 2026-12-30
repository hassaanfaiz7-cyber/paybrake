"""Gemini through Browser Use's ChatGoogle, under a request limit, with every request counted.

The limit sits in the HTTP client, so it also covers the SDK's own retries. A per-minute 429 is waited out here and
the agent never sees it; a daily 429 sets `daily_limit`, and the runner stops. A 503 (Gemini overloaded) is retried
with growing pauses, up to 6 tries in all; one that outlasts them goes through and ends the run as a crash.
"""
import asyncio
import json
import re
import time

import httpx2
from browser_use import ChatGoogle

SPACING_S = 9.0          # at most 6.7 requests a minute (the limit for this test is under 8)
MINUTE_RETRIES = 10      # a 429 that outlasts this many waits is treated like an exhausted quota: stop, resume later
OVERLOAD_PAUSES_S = (5, 10, 20, 40, 80)  # before tries 2 to 6 after a 503
REQUEST_TIMEOUT_S = 900  # Browser Use's per-request deadline also counts our waiting, so give it room


def quota_error(body: bytes) -> dict:
    """What a Gemini 429 says: {"daily": bool, "retry_s": float | None, "quota_ids": [...]}."""
    try:
        error = json.loads(body)
        error = (error[0] if isinstance(error, list) else error)["error"]
        details = [d for d in error.get("details", []) if isinstance(d, dict)]
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return {"daily": False, "retry_s": None, "quota_ids": []}
    ids = [str(v.get("quotaId", "")) for d in details for v in d.get("violations", [])]
    delay = next((d["retryDelay"] for d in details if "retryDelay" in d), None)
    match = re.fullmatch(r"([\d.]+)s", str(delay))
    return {"daily": any("PerDay" in i for i in ids), "retry_s": float(match[1]) if match else None, "quota_ids": ids}


class Throttle(httpx2.AsyncBaseTransport):
    """Spaces requests, waits out per-minute 429s, and counts requests and tokens. One instance per process."""

    def __init__(self, inner=None, spacing_s: float = SPACING_S, sleep=asyncio.sleep, clock=time.monotonic,
                 max_requests: int | None = None):
        self.inner = inner or httpx2.AsyncHTTPTransport()
        self.spacing_s, self.sleep, self.clock, self.max_requests = spacing_s, sleep, clock, max_requests
        self.last = clock()  # also waits before the first request: an earlier process may have just sent one
        self.daily_limit = False
        self.quota_ids: set[str] = set()  # quotas named by 429s; "...FreeTier" shows the key is on the free tier
        self.reset()

    def reset(self) -> None:
        self.gave_up_on: bytes | None = None  # body of the request whose 6 tries all got a 503
        self.counts = {"requests": 0, "minute_429": 0, "daily_429": 0, "overload_503": 0, "other_errors": 0,
                       "input_tokens": 0, "output_tokens": 0}

    async def handle_async_request(self, request):
        content = await request.aread()
        minute_waits = overloads = 0
        while True:
            if self.daily_limit:  # don't spend requests on a quota that is gone
                return httpx2.Response(429, json={"error": {"code": 429, "message": "daily limit reached",
                                                            "status": "RESOURCE_EXHAUSTED"}}, request=request)
            if content and content == self.gave_up_on:  # the SDK's own retry of it: 6 tries are 6, not 18
                return httpx2.Response(503, json={"error": {"code": 503, "message": "overloaded after 6 tries",
                                                            "status": "UNAVAILABLE"}}, request=request)
            if self.max_requests is not None and self.counts["requests"] >= self.max_requests:
                raise RuntimeError("request budget used up")
            wait = self.last + self.spacing_s - self.clock()
            if wait > 0:
                await self.sleep(wait)
            self.last = self.clock()
            self.counts["requests"] += 1
            resp = await self.inner.handle_async_request(request)
            body = await resp.aread()
            await resp.aclose()
            if resp.status_code == 503:
                self.counts["overload_503"] += 1
                if overloads == len(OVERLOAD_PAUSES_S):
                    self.gave_up_on = content
                    return self._copy(resp, body, request)
                print(f"Gemini: overloaded (503), waiting {OVERLOAD_PAUSES_S[overloads]} s", flush=True)
                await self.sleep(OVERLOAD_PAUSES_S[overloads])
                overloads += 1
                continue
            if resp.status_code != 429:
                self._count(resp.status_code, body)
                return self._copy(resp, body, request)
            quota = quota_error(body)
            self.quota_ids.update(quota["quota_ids"])
            if quota["daily"] or minute_waits == MINUTE_RETRIES:
                self.counts["daily_429"] += 1
                self.daily_limit = True
                print("Gemini: daily limit reached", quota["quota_ids"], flush=True)
                return self._copy(resp, body, request)
            minute_waits += 1
            self.counts["minute_429"] += 1
            pause = min(max(quota["retry_s"] or 30.0, 5.0) + 1, 90.0)
            print(f"Gemini: per-minute limit, waiting {pause:.0f} s", flush=True)
            await self.sleep(pause)

    def _count(self, status: int, body: bytes) -> None:
        if status >= 400:
            self.counts["other_errors"] += 1
            return
        try:
            usage = json.loads(body).get("usageMetadata", {})
        except (ValueError, AttributeError):
            return
        self.counts["input_tokens"] += usage.get("promptTokenCount") or 0
        self.counts["output_tokens"] += ((usage.get("candidatesTokenCount") or 0)
                                         + (usage.get("thoughtsTokenCount") or 0))

    @staticmethod
    def _copy(resp, body, request):
        drop = {"content-encoding", "content-length", "transfer-encoding"}  # the body is already decoded
        headers = {k: v for k, v in resp.headers.items() if k.lower() not in drop}
        return httpx2.Response(resp.status_code, headers=headers, content=body, request=request)

    async def aclose(self) -> None:
        pass  # shared by all runs of the process


class ThrottledChatGoogle(ChatGoogle):
    """Browser Use's ChatGoogle, sending its requests through a Throttle. Nothing else differs."""

    def __init__(self, model: str, throttle: Throttle):
        super().__init__(model)
        self.throttle = throttle

    def pydantic_model(self):
        from pydantic_ai.models.google import GoogleModel
        from pydantic_ai.providers.google import GoogleProvider
        client = httpx2.AsyncClient(transport=self.throttle, timeout=httpx2.Timeout(REQUEST_TIMEOUT_S, connect=10))
        return GoogleModel(self.model, provider=GoogleProvider(http_client=client))  # key: GOOGLE_API_KEY

    def model_settings(self) -> dict:
        return {"request_timeout": REQUEST_TIMEOUT_S}
