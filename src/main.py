"""Apify Actor 主入口：GitHub 开发者线索与公开邮箱提取（3 模式 + 智能防限流 + PPE 计费）。"""

from __future__ import annotations

import asyncio
import math
import os
import time
from typing import Any

import httpx
from apify import Actor

from .extractors import (
    build_user_search_query,
    extract_commit_emails_from_events,
    extract_emails_from_repo_commits,
    extract_recent_committers,
    extract_social_and_company_clues,
    is_bot_account,
    parse_repo_slug,
    sanitize_email,
)
from .github_client import GitHubApiClient
from .models import CandidateDeveloper, DeveloperLead, RunConfig, VALID_MODES

PPE_EVENT_NAME = "developer-lead-scraped"


def _normalize_repositories(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, str):
        raw_items = raw.replace(",", "\n").splitlines()
    elif isinstance(raw, list):
        raw_items = [str(item) for item in raw]
    else:
        raw_items = []

    slugs: list[str] = []
    seen: set[str] = set()
    for entry in raw_items:
        slug = parse_repo_slug(entry)
        if not slug:
            continue
        key = slug.lower()
        if key not in seen:
            seen.add(key)
            slugs.append(slug)
    return tuple(slugs)


def build_run_config(actor_input: dict[str, Any]) -> RunConfig:
    """清洗并校验用户输入，自动约束无 Token 模式的并发边界。"""
    mode = str(actor_input.get("mode") or "repo_contributors").strip().lower()
    if mode not in VALID_MODES:
        mode = "repo_contributors"

    repositories = _normalize_repositories(actor_input.get("repositories"))
    if mode in ("repo_contributors", "repo_stargazers") and not repositories:
        repositories = ("fastapi/fastapi",)

    search_query = str(actor_input.get("searchQuery") or "").strip()
    language = str(actor_input.get("language") or "").strip()
    location = str(actor_input.get("location") or "").strip()

    try:
        min_followers = max(0, int(actor_input.get("minFollowers") or 0))
    except (TypeError, ValueError):
        min_followers = 0

    try:
        raw_max_leads = actor_input.get("maxLeads")
        max_leads = 15 if raw_max_leads is None else int(raw_max_leads)
    except (TypeError, ValueError):
        max_leads = 15
    max_leads = max(1, min(1000, max_leads))

    only_with_email = bool(actor_input.get("onlyWithEmail", False))
    include_commit_emails = bool(actor_input.get("includeCommitEmails", True))
    include_recent_committers = bool(actor_input.get("includeRecentCommitters", True))

    github_token = str(
        actor_input.get("githubToken") or os.environ.get("GITHUB_TOKEN") or ""
    ).strip()

    try:
        raw_concurrency = actor_input.get("maxConcurrency")
        default_conc = 6 if github_token else 3
        max_concurrency = default_conc if raw_concurrency is None else int(raw_concurrency)
    except (TypeError, ValueError):
        max_concurrency = 6 if github_token else 3

    if github_token:
        max_concurrency = max(1, min(10, max_concurrency))
    else:
        # 无 Token 模式强制控制并发，避免触发 GitHub 二级限流或瞬间打爆 60 req/hr 配额
        max_concurrency = max(1, min(3, max_concurrency))

    return RunConfig(
        mode=mode,
        repositories=repositories,
        search_query=search_query,
        language=language,
        location=location,
        min_followers=min_followers,
        max_leads=max_leads,
        only_with_email=only_with_email,
        include_commit_emails=include_commit_emails,
        include_recent_committers=include_recent_committers,
        github_token=github_token,
        max_concurrency=max_concurrency,
    )


def _target_candidate_pool_size(config: RunConfig) -> int:
    multiplier = 3 if config.only_with_email else 1.5
    if config.min_followers > 0 and config.mode != "search_users":
        multiplier = max(multiplier, 2.5)
    pool = int(math.ceil(config.max_leads * multiplier))
    cap = 1500 if config.has_token else 45
    return max(config.max_leads, min(cap, pool))


async def discover_candidates(
    config: RunConfig,
    github_client: GitHubApiClient,
) -> list[CandidateDeveloper]:
    """根据运行模式发现去重后的候选开发者列表（自动过滤 Bot）。"""
    target_pool = _target_candidate_pool_size(config)
    candidates: list[CandidateDeveloper] = []
    seen_users: set[str] = set()

    def _add_candidate(
        username: str,
        *,
        source_repo: str | None = None,
        contributions: int | None = None,
        commit_emails: list[str] | None = None,
        account_type: str | None = None,
    ) -> None:
        if is_bot_account(username, account_type):
            return
        key = username.lower()
        if key in seen_users:
            if commit_emails:
                for existing in candidates:
                    if existing.username.lower() == key:
                        for email in commit_emails:
                            if email not in existing.commit_emails:
                                existing.commit_emails.append(email)
                        break
            return
        seen_users.add(key)
        candidates.append(
            CandidateDeveloper(
                username=username,
                source_mode=config.mode,
                source_repo=source_repo,
                contributions=contributions,
                commit_emails=list(commit_emails or []),
            )
        )

    if config.mode == "repo_contributors":
        max_pages = 5 if config.has_token else 1
        for repo_slug in config.repositories:
            if len(candidates) >= target_pool or not github_client.can_make_request():
                break

            repo_commit_emails: dict[str, list[str]] = {}
            recent_committers: list[str] = []

            if config.include_commit_emails or config.include_recent_committers:
                commits = await github_client.fetch_repo_commits(repo_slug, per_page=100, page=1)
                if commits:
                    if config.include_commit_emails:
                        repo_commit_emails = extract_emails_from_repo_commits(commits)
                    if config.include_recent_committers:
                        recent_committers = extract_recent_committers(commits)

            per_page = min(100, max(30, target_pool))
            for page in range(1, max_pages + 1):
                if len(candidates) >= target_pool or not github_client.can_make_request():
                    break
                contributors = await github_client.fetch_repo_contributors(
                    repo_slug,
                    per_page=per_page,
                    page=page,
                )
                if not contributors:
                    break
                for item in contributors:
                    login = str(item.get("login") or "").strip()
                    if not login:
                        continue
                    _add_candidate(
                        login,
                        source_repo=repo_slug,
                        contributions=item.get("contributions"),
                        commit_emails=repo_commit_emails.get(login.lower()),
                        account_type=item.get("type"),
                    )
                if len(contributors) < per_page:
                    break

            if config.include_recent_committers:
                for login in recent_committers:
                    if len(candidates) >= target_pool:
                        break
                    _add_candidate(
                        login,
                        source_repo=repo_slug,
                        contributions=None,
                        commit_emails=repo_commit_emails.get(login.lower()),
                    )

    elif config.mode == "search_users":
        query = build_user_search_query(
            search_query=config.search_query,
            language=config.language,
            location=config.location,
            min_followers=config.min_followers,
        )
        max_pages = 10 if config.has_token else 2
        per_page = min(100, max(30, target_pool))
        for page in range(1, max_pages + 1):
            if len(candidates) >= target_pool or not github_client.can_make_request():
                break
            items = await github_client.search_users(query, per_page=per_page, page=page)
            if not items:
                break
            for item in items:
                login = str(item.get("login") or "").strip()
                if not login:
                    continue
                _add_candidate(login, account_type=item.get("type"))
            if len(items) < per_page:
                break

    elif config.mode == "repo_stargazers":
        max_pages = 10 if config.has_token else 2
        per_page = min(100, max(30, target_pool))
        for repo_slug in config.repositories:
            if len(candidates) >= target_pool or not github_client.can_make_request():
                break
            for page in range(1, max_pages + 1):
                if len(candidates) >= target_pool or not github_client.can_make_request():
                    break
                stargazers = await github_client.fetch_repo_stargazers(
                    repo_slug,
                    per_page=per_page,
                    page=page,
                )
                if not stargazers:
                    break
                for item in stargazers:
                    login = str(item.get("login") or "").strip()
                    if not login:
                        continue
                    _add_candidate(
                        login,
                        source_repo=repo_slug,
                        account_type=item.get("type"),
                    )
                if len(stargazers) < per_page:
                    break

    return candidates


async def enrich_candidate(
    candidate: CandidateDeveloper,
    *,
    config: RunConfig,
    github_client: GitHubApiClient,
) -> DeveloperLead | None:
    """拉取用户完整公开档案与可选公开事件 commit 邮箱，生成结构化线索。"""
    profile = await github_client.fetch_user_profile(candidate.username)
    if not profile:
        return None

    username = str(profile.get("login") or candidate.username).strip()
    account_type = str(profile.get("type") or "User").strip()
    if is_bot_account(username, account_type):
        return None

    followers = int(profile.get("followers") or 0)
    if config.min_followers > 0 and followers < config.min_followers:
        return None

    profile_email = sanitize_email(profile.get("email"))
    commit_emails: list[str] = []
    for email in candidate.commit_emails:
        clean = sanitize_email(email)
        if clean and clean not in commit_emails:
            commit_emails.append(clean)

    # 仅在需要且配额安全时查询 /events/public，避免无 Token 模式撞限流
    need_event_lookup = (
        config.include_commit_emails
        and not commit_emails
        and (profile_email is None or config.has_token)
    )
    if need_event_lookup and github_client.can_fetch_public_events():
        events = await github_client.fetch_user_public_events(username, per_page=30)
        event_emails = extract_commit_emails_from_events(
            events,
            username=username,
            display_name=profile.get("name"),
        )
        for email in event_emails:
            if email not in commit_emails:
                commit_emails.append(email)

    commit_email = commit_emails[0] if commit_emails else None

    all_emails: list[str] = []
    if profile_email:
        all_emails.append(profile_email)
    for email in commit_emails:
        if email not in all_emails:
            all_emails.append(email)

    clues = extract_social_and_company_clues(
        blog=profile.get("blog"),
        bio=profile.get("bio"),
        company=profile.get("company"),
        twitter_username=profile.get("twitter_username"),
        emails=all_emails,
    )

    return DeveloperLead(
        username=username,
        name=(str(profile.get("name")).strip() or None) if profile.get("name") else None,
        profile_email=profile_email,
        commit_email=commit_email,
        all_emails=all_emails,
        company=clues["company"],
        company_domain=clues["company_domain"],
        location=(
            (str(profile.get("location")).strip() or None)
            if profile.get("location")
            else None
        ),
        bio=(str(profile.get("bio")).strip() or None) if profile.get("bio") else None,
        blog=clues["blog"],
        twitter_username=clues["twitter_username"],
        twitter_url=clues["twitter_url"],
        linkedin_url=clues["linkedin_url"],
        social_links=clues["social_links"],
        hireable=profile.get("hireable") if isinstance(profile.get("hireable"), bool) else None,
        followers=followers,
        following=int(profile.get("following") or 0),
        public_repos=int(profile.get("public_repos") or 0),
        public_gists=int(profile.get("public_gists") or 0),
        contributions=candidate.contributions,
        account_type=account_type,
        created_at=profile.get("created_at"),
        updated_at=profile.get("updated_at"),
        profile_url=str(profile.get("html_url") or f"https://github.com/{username}"),
        avatar_url=profile.get("avatar_url"),
        source_mode=candidate.source_mode,
        source_repo=candidate.source_repo,
    )


async def run_github_leads_pipeline(
    actor_input: dict[str, Any],
    *,
    github_client: GitHubApiClient | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """执行候选人发现、档案与邮箱富化、过滤去重与 PPE 计费主流程。"""
    started_at = time.monotonic()
    config = build_run_config(actor_input)

    Actor.log.info(
        f"Starting GitHub Developer Leads Scraper [mode={config.mode}, "
        f"maxLeads={config.max_leads}, onlyWithEmail={config.only_with_email}, "
        f"authenticated={config.has_token}, maxConcurrency={config.max_concurrency}]."
    )

    owns_http = http_client is None and github_client is None
    if github_client is None:
        if http_client is None:
            http_client = httpx.AsyncClient(
                limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
                http2=True,
                verify=True,
            )
        github_client = GitHubApiClient(
            client=http_client,
            token=config.github_token,
            timeout_secs=15.0,
        )

    stats: dict[str, Any] = {
        "mode": config.mode,
        "authenticated": config.has_token,
        "candidatesDiscovered": 0,
        "profilesEnriched": 0,
        "skippedNoEmail": 0,
        "pushedCount": 0,
        "leadsWithEmailCount": 0,
        "leadsWithProfileEmailCount": 0,
        "leadsWithCommitEmailCount": 0,
        "rateLimitReached": False,
        "chargeLimitReached": False,
    }

    pushed_usernames: set[str] = set()

    try:
        candidates = await discover_candidates(config, github_client)
        stats["candidatesDiscovered"] = len(candidates)
        Actor.log.info(f"Discovered {len(candidates)} candidate developers.")

        batch_size = config.max_concurrency
        stop_early = False

        for offset in range(0, len(candidates), batch_size):
            if stop_early or stats["pushedCount"] >= config.max_leads:
                break
            if not github_client.can_make_request():
                stats["rateLimitReached"] = True
                Actor.log.warning(
                    "GitHub API rate limit safety threshold reached. Returning collected leads gracefully."
                )
                break

            remaining_needed = config.max_leads - stats["pushedCount"]
            # 当不需要按邮箱过滤时，精确按剩余需求截断批次，避免浪费 API 配额
            effective_batch_len = (
                batch_size if config.only_with_email else min(batch_size, remaining_needed)
            )
            batch = candidates[offset : offset + effective_batch_len]

            enriched_results = await asyncio.gather(
                *(
                    enrich_candidate(cand, config=config, github_client=github_client)
                    for cand in batch
                ),
                return_exceptions=True,
            )

            for item in enriched_results:
                if stats["pushedCount"] >= config.max_leads:
                    stop_early = True
                    break
                if isinstance(item, Exception) or item is None:
                    continue

                stats["profilesEnriched"] += 1

                if config.only_with_email and not item.primary_email:
                    stats["skippedNoEmail"] += 1
                    continue

                user_key = item.username.lower()
                if user_key in pushed_usernames:
                    continue
                pushed_usernames.add(user_key)

                dataset_item = item.to_dataset_item()
                await Actor.push_data(dataset_item)
                charge_result = await Actor.charge(event_name=PPE_EVENT_NAME, count=1)

                stats["pushedCount"] += 1
                if item.primary_email:
                    stats["leadsWithEmailCount"] += 1
                if item.profile_email:
                    stats["leadsWithProfileEmailCount"] += 1
                if item.commit_email:
                    stats["leadsWithCommitEmailCount"] += 1

                if getattr(charge_result, "event_charge_limit_reached", False):
                    stats["chargeLimitReached"] = True
                    stop_early = True
                    Actor.log.info(
                        "User spending limit (maxTotalChargeUsd) reached. Stopping gracefully."
                    )
                    break

            if github_client.rate_limit.exhausted:
                stats["rateLimitReached"] = True
                break

    finally:
        if owns_http and http_client is not None:
            await http_client.aclose()

    stats["rateLimit"] = github_client.rate_limit.to_summary_dict()
    stats["durationSecs"] = round(time.monotonic() - started_at, 2)
    await Actor.set_value("SUMMARY", stats)

    Actor.log.info(
        f"Finished in {stats['durationSecs']}s: discovered={stats['candidatesDiscovered']}, "
        f"enriched={stats['profilesEnriched']}, pushed={stats['pushedCount']}, "
        f"withEmail={stats['leadsWithEmailCount']}, rateLimitReached={stats['rateLimitReached']}."
    )
    return stats


async def main() -> None:
    """Apify Actor 标准异步生命周期入口。"""
    async with Actor:
        actor_input = await Actor.get_input() or {}
        await run_github_leads_pipeline(actor_input)
