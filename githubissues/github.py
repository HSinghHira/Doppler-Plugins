"""The few requests to GitHub that are needed. Its address is fixed, and redirects are not followed."""

import json
import time
from urllib.parse import quote

import aiohttp

from .errors import GitHubError

API = "https://api.github.com"
VERSION = "2026-03-10"
TIMEOUT = aiohttp.ClientTimeout(total=25, connect=10)
MAX_BYTES = 16 * 1024 * 1024
MAX_WAIT = 6 * 3600


def _seconds(headers) -> int:
    """How long GitHub wants to be left alone, if it says so."""
    after, reset = headers.get("Retry-After", ""), headers.get("X-RateLimit-Reset", "")
    if after.isascii() and after.isdigit():
        wait = int(after)
    elif headers.get("X-RateLimit-Remaining") == "0" and reset.isascii() and reset.isdigit():
        wait = int(reset) - int(time.time())
    else:
        return 0
    return max(1, min(wait, MAX_WAIT))


class GitHub:
    def __init__(self):
        self._session: aiohttp.ClientSession | None = None
        self._closed = False

    async def close(self):
        """For good. Requests that are still running fail right away."""
        self._closed = True
        if self._session is not None:
            await self._session.close()

    async def _send(self, method: str, path: str, token: str, params, body) -> tuple[int, dict, bytes]:
        """Tests replace this."""
        if self._closed:
            raise GitHubError("The plugin is restarting.")
        if self._session is None:
            self._session = aiohttp.ClientSession(
                timeout=TIMEOUT, cookie_jar=aiohttp.DummyCookieJar(),
                headers={"User-Agent": "DopplerGitHubIssues/1.0", "Accept": "application/vnd.github+json",
                         "X-GitHub-Api-Version": VERSION},
            )
        async with self._session.request(
            method, API + path, params=params, json=body, allow_redirects=False,
            headers={"Authorization": f"Bearer {token}"},
        ) as response:
            content = bytearray()
            async for piece in response.content.iter_chunked(64 * 1024):
                content += piece
                if len(content) > MAX_BYTES:
                    raise GitHubError("GitHub's answer is too large.", unclear=True)
            return response.status, response.headers, bytes(content)

    async def _request(self, method: str, path: str, token: str, repository: str, *, params=None, body=None):
        try:
            status, headers, content = await self._send(method, path, token, params, body)
        except TimeoutError:
            raise GitHubError("GitHub took too long to answer.", unclear=True) from None
        except (aiohttp.ClientError, OSError, ValueError) as error:
            # Only the kind of error: its text can hold the whole request.
            raise GitHubError(f"GitHub could not be reached ({type(error).__name__}).", unclear=True) from None
        try:
            data = json.loads(content)
        except (ValueError, RecursionError):
            data = None
        if 200 <= status < 300:
            if data is None:
                raise GitHubError("GitHub's answer could not be read.", unclear=True)
            return data, headers
        raise self._explain(status, headers, data, repository)

    @staticmethod
    def _explain(status: int, headers, data, repository: str) -> GitHubError:
        said = data.get("message") if isinstance(data, dict) else None
        said = said[:150] if isinstance(said, str) else ""
        wait = _seconds(headers)
        if status == 429 or (status == 403 and (wait or "rate limit" in said.lower())):
            return GitHubError("GitHub asks the bot to slow down.", wait=wait or 60)
        if status in (301, 302, 307, 308):
            return GitHubError(f"{repository} was renamed or moved. Enter its new name.")
        if status == 401:
            return GitHubError("GitHub does not accept the token. It may have expired or been deleted.")
        if status == 403:
            return GitHubError(f"The token may not do this in {repository}. It needs read and write access to "
                               "Issues, and the repository must not be archived.")
        if status == 404:
            return GitHubError(f"GitHub does not show {repository} to this token. Check the name, and which "
                               "repositories the token may use.")
        if status == 410:
            return GitHubError(f"Issues are turned off in {repository}.")
        if status >= 500:
            return GitHubError(f"GitHub has a problem of its own (error {status}).", unclear=True, wait=wait)
        return GitHubError(f"GitHub did not accept the text (error {status}{': ' + said if said else ''}).",
                           refused=status in (400, 422))

    @staticmethod
    def _path(repository: str) -> str:
        return "/repos/" + quote(repository)

    # --------------------------------------------------------------- requests

    async def repository(self, token: str, repository: str) -> dict:
        data, headers = await self._request("GET", self._path(repository), token, repository)
        if not isinstance(data, dict):
            raise GitHubError("GitHub's answer could not be read.")
        expires = headers.get("GitHub-Authentication-Token-Expiration") or ""
        return {
            "private": bool(data.get("private")), "issues": bool(data.get("has_issues", True)),
            "archived": bool(data.get("archived")), "expires": expires[:10],
        }

    async def labels(self, token: str, repository: str) -> list[dict]:
        data, _ = await self._request("GET", self._path(repository) + "/labels", token, repository,
                                      params={"per_page": "100"})
        return [{"name": label["name"], "colour": f"#{label.get('color') or '888888'}"}
                for label in self._list(data) if isinstance(label.get("name"), str)]

    async def create(self, token: str, repository: str, title: str, body: str, labels: list[str]) -> dict:
        data, _ = await self._request("POST", self._path(repository) + "/issues", token, repository,
                                      body={"title": title, "body": body, "labels": labels})
        if not isinstance(data, dict) or type(data.get("number")) is not int:
            raise GitHubError("GitHub's answer could not be read.", unclear=True)
        return data

    async def issues(self, token: str, repository: str, **params) -> list[dict]:
        """One page of at most 100. GitHub lists pull requests as well."""
        data, _ = await self._request("GET", self._path(repository) + "/issues", token, repository,
                                      params={"state": "all", "per_page": "100", **params})
        return self._list(data)

    @staticmethod
    def _list(data) -> list[dict]:
        if not isinstance(data, list):
            raise GitHubError("GitHub's answer could not be read.")
        return [item for item in data if isinstance(item, dict)]
