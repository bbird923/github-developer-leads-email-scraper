"""异步 GitHub REST API 客户端：内置限流头解析、无 Token 安全配额预算与优雅降级。"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from .models import RateLimitState

GITHUB_API_BASE = "https://api.github.com"
DEFAULT_USER_AGENT = "apify-github-developer-leads-email-scraper/1.0"

logger = logging.getLogger(__name__)


class GitHubApiClient:
    """面向 GitHub 公开 REST API v3 的轻量异步客户端。"""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient,
        token: str = "",
        timeout_secs: float = 15.0,
        unauthenticated_reserve: int = 2,
        unauthenticated_events_floor: int = 12,
    ) -> None:
        self._client = client
        self._token = token.strip()
        self._timeout = timeout_secs
        self._unauth_reserve = max(0, unauthenticated_reserve)
        self._unauth_events_floor = max(self._unauth_reserve, unauthenticated_events_floor)
        self.rate_limit = RateLimitState()

    @property
    def has_token(self) -> bool:
        return bool(self._token)

    def _build_headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": DEFAULT_USER_AGENT,
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _update_rate_limit(self, response: httpx.Response) -> None:
        self.rate_limit.last_status_code = response.status_code
        headers = response.headers

        limit_raw = headers.get("x-ratelimit-limit")
        remaining_raw = headers.get("x-ratelimit-remaining")
        reset_raw = headers.get("x-ratelimit-reset")

        if limit_raw is not None and limit_raw.isdigit():
            self.rate_limit.limit = int(limit_raw)
        if remaining_raw is not None and remaining_raw.isdigit():
            self.rate_limit.remaining = int(remaining_raw)
        if reset_raw is not None and reset_raw.isdigit():
            self.rate_limit.reset_at = int(reset_raw)

        if response.status_code in (403, 429):
            body_lower = response.text.lower()
            if (
                response.status_code == 429
                or self.rate_limit.remaining == 0
                or "rate limit" in body_lower
                or "secondary rate limit" in body_lower
            ):
                self.rate_limit.exhausted = True

    def can_make_request(self) -> bool:
        """判断是否还有安全配额发起下一次请求。"""
        if self.rate_limit.exhausted:
            return False
        if not self.has_token and self.rate_limit.remaining is not None:
            if self.rate_limit.remaining <= self._unauth_reserve:
                self.rate_limit.exhausted = True
                return False
        return True

    def can_fetch_public_events(self) -> bool:
        """判断是否适合额外调用 /users/{login}/events/public 提取 commit 邮箱。"""
        if not self.can_make_request():
            return False
        if self.has_token:
            return self.rate_limit.remaining is None or self.rate_limit.remaining > 20
        return (
            self.rate_limit.remaining is None
            or self.rate_limit.remaining > self._unauth_events_floor
        )

    async def get_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> Any | None:
        """发起 GET 请求并安全返回 JSON；遇限流、404 或网络异常时优雅降级返回 None。"""
        if not self.can_make_request():
            return None

        url = path if path.startswith("http") else f"{GITHUB_API_BASE}{path}"
        self.rate_limit.requests_made += 1

        try:
            response = await self._client.get(
                url,
                headers=self._build_headers(),
                params=params,
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            logger.warning("GitHub API network error for %s: %s", path, exc)
            return None

        self._update_rate_limit(response)

        if response.status_code == 200:
            try:
                return response.json()
            except ValueError:
                return None

        if response.status_code in (403, 429):
            logger.warning(
                "GitHub API rate limit or forbidden (%s) on %s (remaining=%s).",
                response.status_code,
                path,
                self.rate_limit.remaining,
            )
            return None

        if response.status_code in (404, 422):
            logger.info("GitHub API resource unavailable (%s) for %s.", response.status_code, path)
            return None

        logger.warning(
            "Unexpected GitHub API status %s for %s.",
            response.status_code,
            path,
        )
        return None

    async def fetch_repo_contributors(
        self,
        repo_slug: str,
        *,
        per_page: int = 30,
        page: int = 1,
    ) -> list[dict[str, Any]]:
        data = await self.get_json(
            f"/repos/{repo_slug}/contributors",
            params={"per_page": min(100, max(1, per_page)), "page": max(1, page)},
        )
        return data if isinstance(data, list) else []

    async def fetch_repo_commits(
        self,
        repo_slug: str,
        *,
        per_page: int = 100,
        page: int = 1,
    ) -> list[dict[str, Any]]:
        data = await self.get_json(
            f"/repos/{repo_slug}/commits",
            params={"per_page": min(100, max(1, per_page)), "page": max(1, page)},
        )
        return data if isinstance(data, list) else []

    async def fetch_repo_stargazers(
        self,
        repo_slug: str,
        *,
        per_page: int = 30,
        page: int = 1,
    ) -> list[dict[str, Any]]:
        data = await self.get_json(
            f"/repos/{repo_slug}/stargazers",
            params={"per_page": min(100, max(1, per_page)), "page": max(1, page)},
        )
        return data if isinstance(data, list) else []

    async def search_users(
        self,
        query: str,
        *,
        per_page: int = 30,
        page: int = 1,
    ) -> list[dict[str, Any]]:
        data = await self.get_json(
            "/search/users",
            params={
                "q": query,
                "per_page": min(100, max(1, per_page)),
                "page": max(1, page),
            },
        )
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return data["items"]
        return []

    async def fetch_user_profile(self, username: str) -> dict[str, Any] | None:
        data = await self.get_json(f"/users/{username}")
        return data if isinstance(data, dict) else None

    async def fetch_user_public_events(
        self,
        username: str,
        *,
        per_page: int = 30,
    ) -> list[dict[str, Any]]:
        if not self.can_fetch_public_events():
            return []
        data = await self.get_json(
            f"/users/{username}/events/public",
            params={"per_page": min(100, max(1, per_page))},
        )
        return data if isinstance(data, list) else []
