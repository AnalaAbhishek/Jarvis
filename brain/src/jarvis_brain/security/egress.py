"""Every outbound network call must pass through this guard. The kill switch closes it."""

from __future__ import annotations

from urllib.parse import urlparse

import httpx

_LOCAL = {"127.0.0.1", "localhost", "::1"}


class EgressBlocked(Exception):
    pass


class EgressGuard:
    def __init__(self, allowed_hosts: set[str] | None = None) -> None:
        self._allowed = {h.lower() for h in (allowed_hosts or set())}
        self._severed = False

    @property
    def severed(self) -> bool:
        return self._severed

    def allow(self, host: str) -> None:
        self._allowed.add(host.lower())

    @property
    def host_count(self) -> int:
        return len(self._allowed)

    def sever(self) -> None:
        """Kill switch: block all non-local traffic."""
        self._severed = True

    def restore(self) -> None:
        """Only call after the user has re-authenticated (see KillSwitch.reset)."""
        self._severed = False

    def check(self, url: str) -> None:
        host = (urlparse(url).hostname or "").lower()
        if host in _LOCAL:
            return
        if self._severed:
            raise EgressBlocked("network access is severed (kill switch)")
        if host not in self._allowed:
            raise EgressBlocked(f"host not on the allowlist: {host or '(none)'}")

    def client(self, **kwargs: object) -> httpx.AsyncClient:
        """An httpx client whose every request is checked, including redirects."""
        return httpx.AsyncClient(
            transport=_GuardedTransport(self, httpx.AsyncHTTPTransport()),
            follow_redirects=True,
            **kwargs,  # type: ignore[arg-type]
        )


class _GuardedTransport(httpx.AsyncBaseTransport):
    def __init__(self, guard: EgressGuard, inner: httpx.AsyncBaseTransport) -> None:
        self._guard = guard
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self._guard.check(str(request.url))
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()
