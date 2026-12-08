"""全量单元测试：覆盖 3 种模式参数解析、noreply 过滤、commit 邮箱提取、社媒解析、限流优雅降级、去重、maxLeads 与 PPE 计费。"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from src.extractors import (
    build_user_search_query,
    extract_commit_emails_from_events,
    extract_emails_from_repo_commits,
    extract_recent_committers,
    extract_social_and_company_clues,
    is_bot_account,
    is_noreply_email,
    parse_repo_slug,
    sanitize_email,
)
from src.github_client import GitHubApiClient
from src.main import PPE_EVENT_NAME, build_run_config, run_github_leads_pipeline
from src.models import DeveloperLead


class TestExtractors(unittest.TestCase):
    """纯函数解析与过滤测试。"""

    def test_parse_repo_slug_variants(self) -> None:
        self.assertEqual(parse_repo_slug("fastapi/fastapi"), "fastapi/fastapi")
        self.assertEqual(
            parse_repo_slug("https://github.com/fastapi/fastapi"),
            "fastapi/fastapi",
        )
        self.assertEqual(
            parse_repo_slug("https://github.com/pydantic/pydantic.git"),
            "pydantic/pydantic",
        )
        self.assertEqual(
            parse_repo_slug("https://www.github.com/tiangolo/sqlmodel/tree/main/docs"),
            "tiangolo/sqlmodel",
        )
        self.assertEqual(
            parse_repo_slug("github.com/encode/httpx/"),
            "encode/httpx",
        )

    def test_parse_repo_slug_rejects_invalid(self) -> None:
        self.assertIsNone(parse_repo_slug(""))
        self.assertIsNone(parse_repo_slug("onlyowner"))
        self.assertIsNone(parse_repo_slug("https://gitlab.com/owner/repo"))
        self.assertIsNone(parse_repo_slug("https://github.com/onlyowner"))
        self.assertIsNone(parse_repo_slug("bad owner/repo"))

    def test_is_bot_account(self) -> None:
        self.assertTrue(is_bot_account("dependabot[bot]"))
        self.assertTrue(is_bot_account("github-actions[bot]"))
        self.assertTrue(is_bot_account("release-bot"))
        self.assertTrue(is_bot_account("web-flow"))
        self.assertTrue(is_bot_account("someuser", "Bot"))
        self.assertFalse(is_bot_account("tiangolo", "User"))
        self.assertFalse(is_bot_account("roboticdev", "User"))

    def test_is_noreply_email_filters_hidden_github_addresses(self) -> None:
        self.assertTrue(is_noreply_email("123456+alice@users.noreply.github.com"))
        self.assertTrue(is_noreply_email("alice@users.noreply.github.com"))
        self.assertTrue(is_noreply_email("noreply@github.com"))
        self.assertTrue(is_noreply_email("no-reply@acme.io"))
        self.assertTrue(is_noreply_email("dependabot[bot]@users.noreply.github.com"))
        self.assertTrue(is_noreply_email("user@example.com"))
        self.assertFalse(is_noreply_email("alice@acme.io"))
        self.assertFalse(is_noreply_email("dev.name+oss@gmail.com"))

    def test_sanitize_email_normalizes_and_filters(self) -> None:
        self.assertEqual(sanitize_email("  Alice@Acme.IO  "), "alice@acme.io")
        self.assertEqual(sanitize_email("<bob@devtool.dev>"), "bob@devtool.dev")
        self.assertEqual(sanitize_email("mailto:carol@startup.ai"), "carol@startup.ai")
        self.assertIsNone(sanitize_email("999+bob@users.noreply.github.com"))
        self.assertIsNone(sanitize_email("not-an-email"))
        self.assertIsNone(sanitize_email(None))

    def test_extract_emails_from_repo_commits(self) -> None:
        commits = [
            {
                "author": {"login": "alice", "type": "User"},
                "commit": {"author": {"email": "alice@acme.io"}},
            },
            {
                "author": {"login": "alice", "type": "User"},
                "commit": {"author": {"email": "123+alice@users.noreply.github.com"}},
            },
            {
                "author": {"login": "dependabot[bot]", "type": "Bot"},
                "commit": {"author": {"email": "bot@dependabot.com"}},
            },
            {
                "author": {"login": "Bob", "type": "User"},
                "commit": {"author": {"email": "bob@company.dev"}},
            },
        ]
        result = extract_emails_from_repo_commits(commits)
        self.assertEqual(result, {"alice": ["alice@acme.io"], "bob": ["bob@company.dev"]})

    def test_extract_recent_committers_deduplicates_and_skips_bots(self) -> None:
        commits = [
            {"author": {"login": "Alice", "type": "User"}},
            {"author": {"login": "dependabot[bot]", "type": "Bot"}},
            {"author": {"login": "alice", "type": "User"}},
            {"author": {"login": "charlie", "type": "User"}},
            {"author": None},
        ]
        self.assertEqual(extract_recent_committers(commits), ["Alice", "charlie"])

    def test_extract_commit_emails_from_events_matches_user(self) -> None:
        events = [
            {
                "type": "IssuesEvent",
                "actor": {"login": "alice"},
                "payload": {},
            },
            {
                "type": "PushEvent",
                "actor": {"login": "alice"},
                "payload": {
                    "commits": [
                        {
                            "author": {
                                "name": "Other Contributor",
                                "email": "other@random.org",
                            }
                        },
                        {
                            "author": {
                                "name": "Alice Smith",
                                "email": "alice@users.noreply.github.com",
                            }
                        },
                        {
                            "author": {
                                "name": "Alice Smith",
                                "email": "alice@acme.io",
                            }
                        },
                    ]
                },
            },
        ]
        emails = extract_commit_emails_from_events(
            events,
            username="alice",
            display_name="Alice Smith",
        )
        self.assertEqual(emails, ["alice@acme.io"])

    def test_extract_commit_emails_from_events_single_author_fallback(self) -> None:
        events = [
            {
                "type": "PushEvent",
                "actor": {"login": "devhandle"},
                "payload": {
                    "commits": [
                        {
                            "author": {
                                "name": "J. Doe",
                                "email": "jdoe@rustlabs.io",
                            }
                        }
                    ]
                },
            }
        ]
        emails = extract_commit_emails_from_events(events, username="devhandle", display_name=None)
        self.assertEqual(emails, ["jdoe@rustlabs.io"])

    def test_extract_social_and_company_clues_full(self) -> None:
        clues = extract_social_and_company_clues(
            blog="acme.io",
            bio="Founder building tools. https://linkedin.com/in/alicesmith and https://bsky.app/profile/alice.bsky.social",
            company="@AcmeCorp",
            twitter_username="@alicedev",
            emails=["alice@gmail.com"],
        )
        self.assertEqual(clues["blog"], "https://acme.io")
        self.assertEqual(clues["company"], "AcmeCorp")
        self.assertEqual(clues["company_domain"], "acme.io")
        self.assertEqual(clues["twitter_username"], "alicedev")
        self.assertEqual(clues["twitter_url"], "https://x.com/alicedev")
        self.assertEqual(clues["linkedin_url"], "https://linkedin.com/in/alicesmith")
        self.assertIn("https://bsky.app/profile/alice.bsky.social", clues["social_links"])

    def test_extract_company_domain_prefers_work_email_and_skips_github_io(self) -> None:
        clues_work = extract_social_and_company_clues(
            blog="https://alice.github.io",
            bio=None,
            company="Stripe",
            twitter_username=None,
            emails=["alice@stripe.com"],
        )
        self.assertEqual(clues_work["company_domain"], "stripe.com")

        clues_free = extract_social_and_company_clues(
            blog="https://alice.github.io",
            bio=None,
            company=None,
            twitter_username=None,
            emails=["alice@gmail.com"],
        )
        self.assertIsNone(clues_free["company_domain"])

    def test_build_user_search_query_combinations(self) -> None:
        q1 = build_user_search_query(
            search_query="machine learning",
            language="python",
            location="San Francisco",
            min_followers=50,
        )
        self.assertEqual(
            q1,
            'machine learning language:python location:"San Francisco" followers:>=50 type:user',
        )

        q2 = build_user_search_query(
            search_query="",
            language="language:rust",
            location='location:"New York"',
            min_followers=0,
        )
        self.assertEqual(q2, 'language:rust location:"New York" type:user')

        q3 = build_user_search_query()
        self.assertEqual(q3, "type:user followers:>=10")

    def test_developer_lead_email_source_priority(self) -> None:
        both_same = DeveloperLead(
            username="u1",
            profile_url="https://github.com/u1",
            source_mode="repo_contributors",
            profile_email="a@b.io",
            commit_email="a@b.io",
            all_emails=["a@b.io"],
        )
        self.assertEqual(both_same.email_source, "profile+commit")
        self.assertEqual(both_same.primary_email, "a@b.io")

        commit_only = DeveloperLead(
            username="u2",
            profile_url="https://github.com/u2",
            source_mode="repo_contributors",
            profile_email=None,
            commit_email="c@d.io",
            all_emails=["c@d.io"],
        )
        self.assertEqual(commit_only.email_source, "commit")
        self.assertEqual(commit_only.primary_email, "c@d.io")


class TestRunConfig(unittest.TestCase):
    """3 种模式参数解析与边界校验测试。"""

    def test_default_config_values(self) -> None:
        cfg = build_run_config({})
        self.assertEqual(cfg.mode, "repo_contributors")
        self.assertEqual(cfg.repositories, ("fastapi/fastapi",))
        self.assertEqual(cfg.max_leads, 15)
        self.assertFalse(cfg.only_with_email)
        self.assertTrue(cfg.include_commit_emails)
        self.assertFalse(cfg.has_token)
        self.assertEqual(cfg.max_concurrency, 3)

    def test_invalid_mode_falls_back_to_repo_contributors(self) -> None:
        cfg = build_run_config({"mode": "unknown_mode"})
        self.assertEqual(cfg.mode, "repo_contributors")

    def test_search_users_mode_config(self) -> None:
        cfg = build_run_config(
            {
                "mode": "search_users",
                "searchQuery": "devtools",
                "language": "go",
                "location": "Berlin",
                "minFollowers": 100,
                "maxLeads": 25,
                "onlyWithEmail": True,
            }
        )
        self.assertEqual(cfg.mode, "search_users")
        self.assertEqual(cfg.search_query, "devtools")
        self.assertEqual(cfg.language, "go")
        self.assertEqual(cfg.location, "Berlin")
        self.assertEqual(cfg.min_followers, 100)
        self.assertEqual(cfg.max_leads, 25)
        self.assertTrue(cfg.only_with_email)

    def test_repo_stargazers_mode_normalizes_and_deduplicates_repos(self) -> None:
        cfg = build_run_config(
            {
                "mode": "repo_stargazers",
                "repositories": [
                    "https://github.com/pydantic/pydantic",
                    "pydantic/pydantic",
                    "encode/httpx",
                    "invalid-entry",
                ],
            }
        )
        self.assertEqual(cfg.mode, "repo_stargazers")
        self.assertEqual(cfg.repositories, ("pydantic/pydantic", "encode/httpx"))

    def test_concurrency_capped_without_token_and_expanded_with_token(self) -> None:
        unauth = build_run_config({"maxConcurrency": 10, "githubToken": ""})
        self.assertEqual(unauth.max_concurrency, 3)

        auth = build_run_config({"maxConcurrency": 8, "githubToken": "ghp_test123"})
        self.assertTrue(auth.has_token)
        self.assertEqual(auth.max_concurrency, 8)

    def test_max_leads_clamped_to_valid_bounds(self) -> None:
        low = build_run_config({"maxLeads": 0})
        high = build_run_config({"maxLeads": 99999})
        self.assertEqual(low.max_leads, 1)
        self.assertEqual(high.max_leads, 1000)


class TestGitHubApiClient(unittest.IsolatedAsyncioTestCase):
    """GitHub API 客户端限流解析与降级测试。"""

    async def test_updates_rate_limit_headers_and_sends_token(self) -> None:
        captured_headers: dict[str, str] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured_headers.update(dict(request.headers))
            return httpx.Response(
                200,
                json={"login": "tiangolo"},
                headers={
                    "x-ratelimit-limit": "5000",
                    "x-ratelimit-remaining": "4999",
                    "x-ratelimit-reset": "1800000000",
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = GitHubApiClient(client=http, token="ghp_secret")
            profile = await client.fetch_user_profile("tiangolo")

        self.assertEqual(profile["login"], "tiangolo")
        self.assertEqual(captured_headers.get("authorization"), "Bearer ghp_secret")
        self.assertEqual(client.rate_limit.limit, 5000)
        self.assertEqual(client.rate_limit.remaining, 4999)
        self.assertFalse(client.rate_limit.exhausted)

    async def test_unauthenticated_low_remaining_stops_gracefully(self) -> None:
        call_count = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            return httpx.Response(
                200,
                json={"login": "alice"},
                headers={
                    "x-ratelimit-limit": "60",
                    "x-ratelimit-remaining": "2",
                    "x-ratelimit-reset": "1800000000",
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = GitHubApiClient(client=http, token="", unauthenticated_reserve=2)
            first = await client.fetch_user_profile("alice")
            second = await client.fetch_user_profile("bob")

        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(call_count, 1)
        self.assertTrue(client.rate_limit.exhausted)

    async def test_unauthenticated_events_skipped_when_remaining_below_floor(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"login": "alice"},
                headers={"x-ratelimit-limit": "60", "x-ratelimit-remaining": "10"},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = GitHubApiClient(client=http, token="", unauthenticated_events_floor=12)
            await client.fetch_user_profile("alice")
            self.assertTrue(client.can_make_request())
            self.assertFalse(client.can_fetch_public_events())
            events = await client.fetch_user_public_events("alice")
            self.assertEqual(events, [])

    async def test_403_rate_limit_marks_exhausted_without_raising(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                403,
                json={"message": "API rate limit exceeded"},
                headers={"x-ratelimit-remaining": "0"},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = GitHubApiClient(client=http, token="")
            result = await client.fetch_user_profile("alice")

        self.assertIsNone(result)
        self.assertTrue(client.rate_limit.exhausted)

    async def test_429_marks_exhausted_without_raising(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, json={"message": "Too Many Requests"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = GitHubApiClient(client=http, token="")
            result = await client.fetch_repo_contributors("fastapi/fastapi")

        self.assertEqual(result, [])
        self.assertTrue(client.rate_limit.exhausted)

    async def test_404_returns_empty_and_keeps_running(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                404,
                json={"message": "Not Found"},
                headers={"x-ratelimit-remaining": "55"},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = GitHubApiClient(client=http, token="")
            result = await client.fetch_repo_contributors("missing/repo")

        self.assertEqual(result, [])
        self.assertFalse(client.rate_limit.exhausted)


class TestPipelineEndToEnd(unittest.IsolatedAsyncioTestCase):
    """端到端管线集成测试（Mock HTTP + Mock Actor 存储与 PPE 计费）。"""

    async def _run_with_mock_api(
        self,
        actor_input: dict,
        handler,
        *,
        charge_limit_after: int | None = None,
    ) -> tuple[dict, list[dict], list[tuple[str, int]], dict]:
        pushed_items: list[dict] = []
        charge_calls: list[tuple[str, int]] = []
        kv_store: dict = {}

        async def fake_push_data(item: dict) -> None:
            pushed_items.append(item)

        async def fake_charge(*, event_name: str, count: int = 1):
            charge_calls.append((event_name, count))
            reached = (
                charge_limit_after is not None
                and len(charge_calls) >= charge_limit_after
            )
            return SimpleNamespace(event_charge_limit_reached=reached)

        async def fake_set_value(key: str, value) -> None:
            kv_store[key] = value

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with (
                patch("src.main.Actor.push_data", new=AsyncMock(side_effect=fake_push_data)),
                patch("src.main.Actor.charge", new=AsyncMock(side_effect=fake_charge)),
                patch("src.main.Actor.set_value", new=AsyncMock(side_effect=fake_set_value)),
            ):
                stats = await run_github_leads_pipeline(actor_input, http_client=http)

        return stats, pushed_items, charge_calls, kv_store

    async def test_repo_contributors_pipeline_dedup_commit_emails_and_ppe(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            headers = {"x-ratelimit-limit": "60", "x-ratelimit-remaining": "50"}
            if path == "/repos/acme/sdk/commits":
                return httpx.Response(
                    200,
                    headers=headers,
                    json=[
                        {
                            "author": {"login": "alice", "type": "User"},
                            "commit": {"author": {"email": "alice@acme.io"}},
                        },
                        {
                            "author": {"login": "recentdev", "type": "User"},
                            "commit": {"author": {"email": "recent@dev.io"}},
                        },
                    ],
                )
            if path == "/repos/acme/sdk/contributors":
                return httpx.Response(
                    200,
                    headers=headers,
                    json=[
                        {"login": "alice", "type": "User", "contributions": 120},
                        {"login": "Alice", "type": "User", "contributions": 120},
                        {"login": "dependabot[bot]", "type": "Bot", "contributions": 50},
                        {"login": "bob", "type": "User", "contributions": 40},
                    ],
                )
            if path == "/users/alice":
                return httpx.Response(
                    200,
                    headers=headers,
                    json={
                        "login": "alice",
                        "name": "Alice Chen",
                        "email": None,
                        "company": "@Acme",
                        "location": "San Francisco",
                        "blog": "https://acme.io",
                        "twitter_username": "alicechen",
                        "hireable": True,
                        "followers": 350,
                        "following": 20,
                        "public_repos": 42,
                        "public_gists": 5,
                        "type": "User",
                        "html_url": "https://github.com/alice",
                    },
                )
            if path == "/users/bob":
                return httpx.Response(
                    200,
                    headers=headers,
                    json={
                        "login": "bob",
                        "name": "Bob Lee",
                        "email": "bob@boblee.dev",
                        "company": "BobLabs",
                        "location": "London",
                        "blog": "",
                        "followers": 80,
                        "following": 10,
                        "public_repos": 15,
                        "public_gists": 0,
                        "type": "User",
                        "html_url": "https://github.com/bob",
                    },
                )
            if path == "/users/recentdev":
                return httpx.Response(
                    200,
                    headers=headers,
                    json={
                        "login": "recentdev",
                        "name": "Recent Dev",
                        "email": None,
                        "followers": 15,
                        "following": 5,
                        "public_repos": 8,
                        "public_gists": 0,
                        "type": "User",
                        "html_url": "https://github.com/recentdev",
                    },
                )
            return httpx.Response(200, headers=headers, json=[])

        stats, items, charges, kv = await self._run_with_mock_api(
            {
                "mode": "repo_contributors",
                "repositories": ["https://github.com/acme/sdk"],
                "maxLeads": 10,
            },
            handler,
        )

        self.assertEqual(stats["pushedCount"], 3)
        self.assertEqual([i["username"] for i in items], ["alice", "bob", "recentdev"])
        self.assertEqual(items[0]["commitEmail"], "alice@acme.io")
        self.assertEqual(items[0]["emailSource"], "commit")
        self.assertEqual(items[0]["companyDomain"], "acme.io")
        self.assertEqual(items[1]["profileEmail"], "bob@boblee.dev")
        self.assertEqual(items[2]["commitEmail"], "recent@dev.io")
        self.assertEqual(charges, [(PPE_EVENT_NAME, 1)] * 3)
        self.assertIn("SUMMARY", kv)

    async def test_search_users_mode_and_min_followers_filter(self) -> None:
        captured_query = ""

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal captured_query
            headers = {"x-ratelimit-limit": "60", "x-ratelimit-remaining": "45"}
            if request.url.path == "/search/users":
                captured_query = request.url.params.get("q", "")
                return httpx.Response(
                    200,
                    headers=headers,
                    json={
                        "items": [
                            {"login": "lowfollow", "type": "User"},
                            {"login": "highfollow", "type": "User"},
                        ]
                    },
                )
            if request.url.path == "/users/lowfollow":
                return httpx.Response(
                    200,
                    headers=headers,
                    json={"login": "lowfollow", "followers": 5, "public_repos": 2, "type": "User"},
                )
            if request.url.path == "/users/highfollow":
                return httpx.Response(
                    200,
                    headers=headers,
                    json={
                        "login": "highfollow",
                        "email": "hi@pythonista.dev",
                        "followers": 250,
                        "public_repos": 30,
                        "type": "User",
                    },
                )
            return httpx.Response(200, headers=headers, json=[])

        stats, items, charges, _ = await self._run_with_mock_api(
            {
                "mode": "search_users",
                "searchQuery": "ai",
                "language": "python",
                "location": "New York",
                "minFollowers": 100,
                "maxLeads": 5,
            },
            handler,
        )

        self.assertIn('location:"New York"', captured_query)
        self.assertIn("language:python", captured_query)
        self.assertEqual(stats["pushedCount"], 1)
        self.assertEqual(items[0]["username"], "highfollow")
        self.assertEqual(len(charges), 1)

    async def test_repo_stargazers_mode_extracts_commit_email_from_events(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            headers = {"x-ratelimit-limit": "60", "x-ratelimit-remaining": "40"}
            if request.url.path == "/repos/owner/tool/stargazers":
                return httpx.Response(
                    200,
                    headers=headers,
                    json=[{"login": "staruser", "type": "User"}],
                )
            if request.url.path == "/users/staruser":
                return httpx.Response(
                    200,
                    headers=headers,
                    json={
                        "login": "staruser",
                        "name": "Star User",
                        "email": None,
                        "followers": 42,
                        "public_repos": 9,
                        "type": "User",
                    },
                )
            if request.url.path == "/users/staruser/events/public":
                return httpx.Response(
                    200,
                    headers=headers,
                    json=[
                        {
                            "type": "PushEvent",
                            "actor": {"login": "staruser"},
                            "payload": {
                                "commits": [
                                    {
                                        "author": {
                                            "name": "Star User",
                                            "email": "star@company.io",
                                        }
                                    }
                                ]
                            },
                        }
                    ],
                )
            return httpx.Response(200, headers=headers, json=[])

        stats, items, _, _ = await self._run_with_mock_api(
            {
                "mode": "repo_stargazers",
                "repositories": ["owner/tool"],
                "maxLeads": 5,
            },
            handler,
        )

        self.assertEqual(stats["pushedCount"], 1)
        self.assertEqual(items[0]["email"], "star@company.io")
        self.assertEqual(items[0]["emailSource"], "commit")
        self.assertEqual(items[0]["sourceRepo"], "owner/tool")

    async def test_only_with_email_filters_and_does_not_charge_skipped(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            headers = {"x-ratelimit-limit": "60", "x-ratelimit-remaining": "40"}
            if request.url.path == "/repos/org/app/stargazers":
                return httpx.Response(
                    200,
                    headers=headers,
                    json=[
                        {"login": "noemail", "type": "User"},
                        {"login": "hasemail", "type": "User"},
                    ],
                )
            if request.url.path == "/users/noemail":
                return httpx.Response(
                    200,
                    headers=headers,
                    json={
                        "login": "noemail",
                        "email": "123+noemail@users.noreply.github.com",
                        "followers": 10,
                        "public_repos": 3,
                        "type": "User",
                    },
                )
            if request.url.path == "/users/hasemail":
                return httpx.Response(
                    200,
                    headers=headers,
                    json={
                        "login": "hasemail",
                        "email": "real@builder.io",
                        "followers": 20,
                        "public_repos": 5,
                        "type": "User",
                    },
                )
            return httpx.Response(200, headers=headers, json=[])

        stats, items, charges, _ = await self._run_with_mock_api(
            {
                "mode": "repo_stargazers",
                "repositories": ["org/app"],
                "onlyWithEmail": True,
                "includeCommitEmails": False,
                "maxLeads": 5,
            },
            handler,
        )

        self.assertEqual(stats["pushedCount"], 1)
        self.assertEqual(stats["skippedNoEmail"], 1)
        self.assertEqual(items[0]["username"], "hasemail")
        self.assertEqual(len(charges), 1)

    async def test_max_leads_strictly_caps_output_and_charges(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            headers = {"x-ratelimit-limit": "60", "x-ratelimit-remaining": "50"}
            if request.url.path == "/repos/org/popular/stargazers":
                return httpx.Response(
                    200,
                    headers=headers,
                    json=[{"login": f"dev{i}", "type": "User"} for i in range(1, 8)],
                )
            if request.url.path.startswith("/users/dev"):
                login = request.url.path.split("/")[-1]
                return httpx.Response(
                    200,
                    headers=headers,
                    json={
                        "login": login,
                        "email": f"{login}@example.dev",
                        "followers": 10,
                        "public_repos": 4,
                        "type": "User",
                    },
                )
            return httpx.Response(200, headers=headers, json=[])

        stats, items, charges, _ = await self._run_with_mock_api(
            {
                "mode": "repo_stargazers",
                "repositories": ["org/popular"],
                "includeCommitEmails": False,
                "maxLeads": 2,
            },
            handler,
        )

        self.assertEqual(stats["pushedCount"], 2)
        self.assertEqual(len(items), 2)
        self.assertEqual(len(charges), 2)

    async def test_mid_run_rate_limit_degrades_gracefully(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/repos/org/repo/stargazers":
                return httpx.Response(
                    200,
                    headers={"x-ratelimit-limit": "60", "x-ratelimit-remaining": "10"},
                    json=[
                        {"login": "u1", "type": "User"},
                        {"login": "u2", "type": "User"},
                    ],
                )
            if request.url.path == "/users/u1":
                return httpx.Response(
                    200,
                    headers={"x-ratelimit-limit": "60", "x-ratelimit-remaining": "3"},
                    json={"login": "u1", "email": "u1@dev.io", "followers": 1, "public_repos": 1},
                )
            return httpx.Response(
                403,
                headers={"x-ratelimit-limit": "60", "x-ratelimit-remaining": "0"},
                json={"message": "API rate limit exceeded"},
            )

        stats, items, charges, _ = await self._run_with_mock_api(
            {
                "mode": "repo_stargazers",
                "repositories": ["org/repo"],
                "includeCommitEmails": False,
                "maxConcurrency": 1,
                "maxLeads": 5,
            },
            handler,
        )

        self.assertTrue(stats["rateLimitReached"])
        self.assertEqual(stats["pushedCount"], 1)
        self.assertEqual(items[0]["username"], "u1")
        self.assertEqual(len(charges), 1)

    async def test_charge_limit_reached_stops_early(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            headers = {"x-ratelimit-limit": "60", "x-ratelimit-remaining": "50"}
            if request.url.path == "/repos/org/repo/stargazers":
                return httpx.Response(
                    200,
                    headers=headers,
                    json=[{"login": f"u{i}", "type": "User"} for i in range(1, 5)],
                )
            if request.url.path.startswith("/users/u"):
                login = request.url.path.split("/")[-1]
                return httpx.Response(
                    200,
                    headers=headers,
                    json={"login": login, "followers": 5, "public_repos": 2},
                )
            return httpx.Response(200, headers=headers, json=[])

        stats, items, charges, _ = await self._run_with_mock_api(
            {
                "mode": "repo_stargazers",
                "repositories": ["org/repo"],
                "includeCommitEmails": False,
                "maxLeads": 4,
            },
            handler,
            charge_limit_after=2,
        )

        self.assertTrue(stats["chargeLimitReached"])
        self.assertEqual(stats["pushedCount"], 2)
        self.assertEqual(len(items), 2)
        self.assertEqual(len(charges), 2)


if __name__ == "__main__":
    unittest.main()
