"""Requests to the three fixed addresses that list free games."""

import asyncio
import json
from urllib.parse import urlsplit

import aiohttp

from .errors import SourceError

USER_AGENT = "Mozilla/5.0 (compatible; DopplerFreeGames/1.0)"
TIMEOUT = aiohttp.ClientTimeout(total=20, connect=10)
MAX_SIZE = 8 * 1024 * 1024


class Web:
    def __init__(self):
        self._session: aiohttp.ClientSession | None = None
        self._closed = False

    async def close(self):
        """For good. Requests that are still running fail right away."""
        self._closed = True
        if self._session is not None:
            await self._session.close()

    async def json(self, url: str, params: dict | None = None) -> tuple[int, object]:
        """The status and the decoded answer. Redirects are not followed."""
        if self._closed:
            raise SourceError("The plugin is restarting.")
        if self._session is None:
            self._session = aiohttp.ClientSession(
                cookie_jar=aiohttp.DummyCookieJar(), timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}
            )
        host = urlsplit(url).hostname
        try:
            async with self._session.get(url, params=params, allow_redirects=False) as response:
                body = bytearray()
                async for piece in response.content.iter_chunked(64 * 1024):
                    body += piece
                    if len(body) > MAX_SIZE:
                        raise SourceError(f"The answer from {host} is too large.")
                status = response.status
        except TimeoutError:
            raise SourceError(f"{host} took too long to answer.") from None
        except (aiohttp.ClientError, OSError) as error:
            raise SourceError(f"{host} could not be reached ({type(error).__name__}).") from None
        if not 200 <= status < 300:
            raise SourceError(f"{host} refused the request (error {status}).")
        try:
            return status, await asyncio.to_thread(json.loads, bytes(body))
        except (ValueError, RecursionError):
            raise SourceError(f"The answer from {host} could not be read.") from None
