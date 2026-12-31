"""Requests to other websites, with limits on where they may go and how much they may return."""

import asyncio
import ipaddress
import json
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver

from .errors import SourceError

USER_AGENT = "Mozilla/5.0 (compatible; DopplerSocialAlerts/1.0; +https://github.com/HSinghHira/Doppler-Plugins)"
TIMEOUT = aiohttp.ClientTimeout(total=25, connect=10)
MAX_REDIRECTS = 5
MAX_RETRY_AFTER = 6 * 3600
REDIRECTS = {301, 302, 303, 307, 308}
BLOCKED = "That address is in a private network. To allow this, turn on feeds from your own network in the settings."


def is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.partition("%")[0])
    except ValueError:
        return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_global and not ip.is_multicast


class _Blocked(OSError):
    pass


class _Resolver(AbstractResolver):
    """Looks names up as usual, but refuses private addresses.

    Checking here, rather than before the request, leaves no moment in which a
    name could be pointed somewhere else after it was checked.
    """

    def __init__(self, inner: AbstractResolver, web: "Web"):
        self.inner, self.web = inner, web

    async def resolve(self, host, port=0, family=socket.AF_INET):
        found = await self.inner.resolve(host, port, family)
        if self.web.allow_local:
            return found
        allowed = [entry for entry in found if is_public(entry["host"])]
        if found and not allowed:
            raise _Blocked(BLOCKED)
        return allowed

    async def close(self):
        await self.inner.close()


@dataclass(frozen=True)
class Answer:
    status: int
    headers: dict
    body: bytes
    url: str

    def json(self) -> dict:
        try:
            data = json.loads(self.body)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            raise SourceError("The answer could not be read.")
        return data


def _retry_after(headers) -> int:
    value = headers.get("Retry-After", "")
    return min(int(value), MAX_RETRY_AFTER) if value.isascii() and value.isdigit() else 0


class Web:
    def __init__(self):
        self.allow_local = False
        self._session: aiohttp.ClientSession | None = None
        self._closed = False

    def _open(self) -> aiohttp.ClientSession:
        if self._closed:
            raise SourceError("The plugin is restarting.")
        if self._session is None:
            self._session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(resolver=_Resolver(aiohttp.DefaultResolver(), self), limit=20),
                cookie_jar=aiohttp.DummyCookieJar(), timeout=TIMEOUT, headers={"User-Agent": USER_AGENT},
            )
        return self._session

    async def close(self):
        """For good. Requests that are still running fail right away."""
        self._closed = True
        if self._session is not None:
            await self._session.close()

    def check(self, url: str) -> str:
        try:
            parts = urlsplit(url)
            host, _ = parts.hostname, parts.port
        except ValueError:
            host = None
        if not host or parts.scheme not in ("http", "https") or len(url) > 2000 or not url.isprintable() or " " in url:
            raise SourceError("That is not a valid web address.", "missing")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return url  # A name, which the resolver checks.
        if not self.allow_local and not is_public(host):
            raise SourceError(BLOCKED, "missing")
        return url

    async def page(self, url: str, *, headers=None, limit: int = 12 * 1024 * 1024) -> Answer:
        """Fetch an address that people entered, following redirects."""
        for _ in range(MAX_REDIRECTS + 1):
            answer = await self._request("GET", self.check(url), limit, headers=headers)
            target = answer.headers.get("Location")
            if answer.status not in REDIRECTS or not target:
                return answer
            url = urljoin(url, target)
        raise SourceError("That address redirects too often.")

    async def api(self, method: str, url: str, **options) -> Answer:
        """Call a fixed address. Redirects are not followed, so keys stay with their platform."""
        return await self._request(method, url, 4 * 1024 * 1024, **options)

    async def _request(self, method: str, url: str, limit: int, **options) -> Answer:
        host = urlsplit(url).hostname
        try:
            async with self._open().request(method, url, allow_redirects=False, **options) as response:
                body = bytearray()
                async for piece in response.content.iter_chunked(64 * 1024):
                    body += piece
                    if len(body) > limit:
                        raise SourceError(f"The answer from {host} is too large.")
                answer = Answer(response.status, dict(response.headers), bytes(body), url)
                # Not every server spells it the same way, which a plain dict would notice.
                if "Location" in response.headers:
                    answer.headers["Location"] = response.headers["Location"]
                retry = _retry_after(response.headers)
        except _Blocked as error:
            raise SourceError(BLOCKED, "missing") from error
        except TimeoutError:
            raise SourceError(f"{host} took too long to answer.") from None
        except (aiohttp.ClientError, ValueError) as error:
            if isinstance(error, aiohttp.ClientConnectorError) and isinstance(error.os_error, _Blocked):
                raise SourceError(BLOCKED, "missing") from None
            # Only the kind of error: its text can hold the whole request.
            raise SourceError(f"{host} could not be reached ({type(error).__name__}).") from None
        if answer.status == 429:
            raise SourceError(f"{host} asks to slow down.", retry_after=retry or 900)
        if answer.status >= 500:
            raise SourceError(f"{host} has a problem of its own (error {answer.status}).", retry_after=retry)
        return answer


async def gather_limited(jobs, limit: int = 4) -> list:
    """The results in order, with expected failures in place of results."""
    gate = asyncio.Semaphore(limit)

    async def one(job):
        async with gate:
            try:
                return await job
            except SourceError as error:
                return error

    return await asyncio.gather(*map(one, jobs))
