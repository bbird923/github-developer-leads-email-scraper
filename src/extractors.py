"""纯函数提取与清洗工具：仓库 slug 解析、noreply 邮箱过滤、commit 邮箱提取、社媒与公司线索解析。"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$"
)
_URL_RE = re.compile(r"https?://[^\s<>\"'()]+", re.IGNORECASE)
_REPO_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")

_NOREPLY_DOMAINS: frozenset[str] = frozenset(
    {
        "users.noreply.github.com",
        "noreply.github.com",
        "github.com",
        "example.com",
        "example.org",
        "example.net",
        "localhost",
        "localdomain",
        "invalid",
        "test.com",
    }
)

_NOREPLY_LOCAL_PREFIXES: tuple[str, ...] = (
    "noreply",
    "no-reply",
    "no_reply",
    "donotreply",
    "do-not-reply",
    "dependabot",
    "renovate",
    "github-actions",
    "pre-commit-ci",
    "codecov",
    "snyk-bot",
)

_FREE_EMAIL_DOMAINS: frozenset[str] = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "yahoo.com",
        "yahoo.co.uk",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "msn.com",
        "icloud.com",
        "me.com",
        "mac.com",
        "proton.me",
        "protonmail.com",
        "pm.me",
        "fastmail.com",
        "hey.com",
        "aol.com",
        "qq.com",
        "163.com",
        "126.com",
        "foxmail.com",
        "gmx.com",
        "gmx.de",
        "yandex.ru",
        "yandex.com",
        "mail.ru",
        "zoho.com",
    }
)

_NON_COMPANY_HOST_SUFFIXES: tuple[str, ...] = (
    "github.com",
    "github.io",
    "gitlab.com",
    "gitlab.io",
    "twitter.com",
    "x.com",
    "linkedin.com",
    "youtube.com",
    "youtu.be",
    "bsky.app",
    "mastodon.social",
    "hachyderm.io",
    "fosstodon.org",
    "medium.com",
    "dev.to",
    "substack.com",
    "linktr.ee",
    "bio.link",
    "about.me",
    "notion.site",
    "vercel.app",
    "netlify.app",
    "pages.dev",
    "t.me",
    "instagram.com",
    "facebook.com",
    "reddit.com",
    "threads.net",
    "npmjs.com",
    "pypi.org",
)

_SOCIAL_HOST_KEYWORDS: tuple[str, ...] = (
    "twitter.com",
    "x.com",
    "linkedin.com",
    "bsky.app",
    "mastodon.",
    "hachyderm.io",
    "fosstodon.org",
    "youtube.com",
    "youtu.be",
    "dev.to",
    "medium.com",
    "substack.com",
    "threads.net",
    "t.me",
    "instagram.com",
    "kaggle.com",
    "huggingface.co",
)


def parse_repo_slug(raw: str) -> str | None:
    """将 'owner/repo' 或完整 GitHub 仓库 URL 规范化为 'owner/repo'。"""
    if not raw or not isinstance(raw, str):
        return None

    cleaned = raw.strip().strip("/")
    if not cleaned:
        return None

    if cleaned.lower().startswith(("http://", "https://")):
        parsed = urlparse(cleaned)
        host = (parsed.netloc or "").lower()
        if host.startswith("www."):
            host = host[4:]
        if host != "github.com":
            return None
        path_parts = [p for p in parsed.path.split("/") if p]
    elif cleaned.lower().startswith(("github.com/", "www.github.com/")):
        parts = cleaned.split("/")
        path_parts = [p for p in parts[1:] if p]
    else:
        path_parts = [p for p in cleaned.split("/") if p]

    if len(path_parts) < 2:
        return None

    owner = path_parts[0].strip()
    repo = path_parts[1].strip()
    if repo.endswith(".git"):
        repo = repo[:-4]

    if not owner or not repo:
        return None
    if not _REPO_SEGMENT_RE.match(owner) or not _REPO_SEGMENT_RE.match(repo):
        return None

    return f"{owner}/{repo}"


def is_bot_account(username: str, account_type: str | None = None) -> bool:
    """识别 GitHub Bot 账号，避免自动化机器人污染开发者线索列表。"""
    if account_type and account_type.lower() == "bot":
        return True
    lower = (username or "").strip().lower()
    if not lower:
        return True
    if lower.endswith("[bot]") or lower.endswith("-bot") or lower.endswith("_bot"):
        return True
    if lower in {"dependabot", "renovate", "github-actions", "web-flow", "pre-commit-ci"}:
        return True
    return False


def is_noreply_email(email: str) -> bool:
    """判断邮箱是否为 GitHub 隐藏邮箱、noreply 邮箱或占位/机器人邮箱。"""
    cleaned = (email or "").strip().lower()
    if not cleaned or "@" not in cleaned:
        return True

    local, _, domain = cleaned.partition("@")
    if not local or not domain:
        return True

    if domain in _NOREPLY_DOMAINS or domain.endswith(".noreply.github.com"):
        return True
    if "noreply" in domain or "no-reply" in domain:
        return True
    if "[bot]" in local or local.endswith("bot") and domain.endswith("github.com"):
        return True
    for prefix in _NOREPLY_LOCAL_PREFIXES:
        if local == prefix or local.startswith(f"{prefix}+") or local.startswith(f"{prefix}."):
            return True

    return False


def sanitize_email(raw: str | None) -> str | None:
    """校验并返回干净的真实邮箱；若为空、格式非法或 noreply 则返回 None。"""
    if not raw or not isinstance(raw, str):
        return None

    cleaned = raw.strip().strip("<>").strip(".,;:").lower()
    if cleaned.startswith("mailto:"):
        cleaned = cleaned[7:].strip()

    if not _EMAIL_RE.match(cleaned):
        return None
    if is_noreply_email(cleaned):
        return None
    return cleaned


def extract_emails_from_repo_commits(commits: list[dict[str, Any]]) -> dict[str, list[str]]:
    """从仓库 /commits 响应中按 GitHub login（小写）提取真实非 noreply 邮箱。"""
    mapping: dict[str, list[str]] = {}
    for item in commits:
        if not isinstance(item, dict):
            continue
        author_obj = item.get("author")
        if not isinstance(author_obj, dict):
            continue
        login = str(author_obj.get("login") or "").strip()
        if not login or is_bot_account(login, author_obj.get("type")):
            continue

        commit_obj = item.get("commit") or {}
        commit_author = commit_obj.get("author") or {}
        email = sanitize_email(commit_author.get("email"))
        if not email:
            continue

        key = login.lower()
        bucket = mapping.setdefault(key, [])
        if email not in bucket:
            bucket.append(email)

    return mapping


def extract_recent_committers(commits: list[dict[str, Any]]) -> list[str]:
    """从仓库 /commits 响应按时间先后提取去重后的近期提交者用户名列表。"""
    seen: set[str] = set()
    result: list[str] = []
    for item in commits:
        if not isinstance(item, dict):
            continue
        author_obj = item.get("author")
        if not isinstance(author_obj, dict):
            continue
        login = str(author_obj.get("login") or "").strip()
        if not login or is_bot_account(login, author_obj.get("type")):
            continue
        lower = login.lower()
        if lower not in seen:
            seen.add(lower)
            result.append(login)
    return result


def extract_commit_emails_from_events(
    events: list[dict[str, Any]],
    *,
    username: str,
    display_name: str | None = None,
) -> list[str]:
    """从 /users/{login}/events/public 的 PushEvent 中提取归属当前用户的非 noreply 邮箱。"""
    user_lower = (username or "").strip().lower()
    name_lower = (display_name or "").strip().lower()

    matched: list[str] = []
    fallback: list[str] = []

    for event in events:
        if not isinstance(event, dict) or event.get("type") != "PushEvent":
            continue
        actor = event.get("actor") or {}
        actor_login = str(actor.get("login") or "").strip().lower()
        if actor_login and user_lower and actor_login != user_lower:
            continue

        payload = event.get("payload") or {}
        commits = payload.get("commits") or []
        if not isinstance(commits, list):
            continue

        distinct_authors: set[str] = set()
        valid_entries: list[tuple[str, str]] = []
        for commit in commits:
            if not isinstance(commit, dict):
                continue
            author = commit.get("author") or {}
            author_name = str(author.get("name") or "").strip().lower()
            email = sanitize_email(author.get("email"))
            if not email:
                continue
            distinct_authors.add(author_name or email)
            valid_entries.append((author_name, email))

        for author_name, email in valid_entries:
            local_part = email.split("@", 1)[0]
            is_direct_match = False
            if user_lower and (
                author_name == user_lower
                or user_lower in author_name
                or user_lower in local_part
            ):
                is_direct_match = True
            elif name_lower and author_name and (
                author_name == name_lower
                or name_lower in author_name
                or author_name in name_lower
            ):
                is_direct_match = True

            if is_direct_match:
                if email not in matched:
                    matched.append(email)
            elif len(distinct_authors) == 1:
                if email not in fallback:
                    fallback.append(email)

    return matched if matched else fallback


def normalize_url(raw: str | None) -> str | None:
    """规范化 URL 字符串，自动补全 https:// 前缀并清理尾部标点。"""
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip().rstrip(".,;)")
    if not cleaned:
        return None
    if cleaned.startswith("@"):
        return None
    if not re.match(r"^https?://", cleaned, re.IGNORECASE):
        if "." not in cleaned or " " in cleaned:
            return None
        cleaned = f"https://{cleaned}"
    parsed = urlparse(cleaned)
    if not parsed.netloc or "." not in parsed.netloc:
        return None
    return cleaned


def clean_company_name(raw: str | None) -> str | None:
    """清理 GitHub profile 中的公司字段（去除前导 @ 与多余空白）。"""
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned.startswith("@") and " " not in cleaned:
        cleaned = cleaned[1:].strip()
    return cleaned or None


def _extract_hostname(url: str | None) -> str | None:
    if not url:
        return None
    parsed = urlparse(url)
    host = (parsed.netloc or "").lower().strip()
    if host.startswith("www."):
        host = host[4:]
    return host or None


def _is_non_company_host(host: str) -> bool:
    for suffix in _NON_COMPANY_HOST_SUFFIXES:
        if host == suffix or host.endswith(f".{suffix}"):
            return True
    return False


def _is_social_url(url: str) -> bool:
    host = _extract_hostname(url) or ""
    return any(keyword in host for keyword in _SOCIAL_HOST_KEYWORDS)


def extract_social_and_company_clues(
    *,
    blog: str | None,
    bio: str | None,
    company: str | None,
    twitter_username: str | None,
    emails: list[str] | None = None,
) -> dict[str, Any]:
    """从 blog、bio、twitter_username、company 与邮箱中提取社媒链接和公司域名线索。"""
    normalized_blog = normalize_url(blog)
    cleaned_company = clean_company_name(company)

    twitter_handle = (twitter_username or "").strip().lstrip("@") or None
    twitter_url: str | None = f"https://x.com/{twitter_handle}" if twitter_handle else None
    linkedin_url: str | None = None
    social_links: list[str] = []

    def _add_social(url: str) -> None:
        if url not in social_links:
            social_links.append(url)

    if twitter_url:
        _add_social(twitter_url)

    candidate_urls: list[str] = []
    if normalized_blog:
        candidate_urls.append(normalized_blog)
    if bio and isinstance(bio, str):
        for match in _URL_RE.findall(bio):
            norm = normalize_url(match)
            if norm:
                candidate_urls.append(norm)

    for url in candidate_urls:
        host = _extract_hostname(url) or ""
        if host in {"twitter.com", "x.com"}:
            if not twitter_url:
                twitter_url = url
            if not twitter_handle:
                path_parts = [p for p in urlparse(url).path.split("/") if p]
                if path_parts:
                    twitter_handle = path_parts[0].lstrip("@")
            _add_social(url)
        elif "linkedin.com" in host:
            if not linkedin_url:
                linkedin_url = url
            _add_social(url)
        elif _is_social_url(url):
            _add_social(url)

    # 推断公司域名：优先使用非免费邮箱域，其次使用非社媒/非个人托管平台的 blog 主机名
    company_domain: str | None = None
    for email in emails or []:
        if "@" not in email:
            continue
        domain = email.split("@", 1)[1].lower().strip()
        if domain and domain not in _FREE_EMAIL_DOMAINS and not _is_non_company_host(domain):
            company_domain = domain
            break

    if not company_domain and normalized_blog:
        blog_host = _extract_hostname(normalized_blog)
        if blog_host and not _is_non_company_host(blog_host):
            company_domain = blog_host

    return {
        "blog": normalized_blog,
        "company": cleaned_company,
        "company_domain": company_domain,
        "twitter_username": twitter_handle,
        "twitter_url": twitter_url,
        "linkedin_url": linkedin_url,
        "social_links": social_links,
    }


def build_user_search_query(
    *,
    search_query: str = "",
    language: str = "",
    location: str = "",
    min_followers: int = 0,
) -> str:
    """组装 GitHub /search/users 查询表达式。"""
    parts: list[str] = []

    base = (search_query or "").strip()
    if base:
        parts.append(base)

    lang = (language or "").strip()
    if lang:
        if lang.lower().startswith("language:"):
            parts.append(lang)
        else:
            parts.append(f"language:{lang}")

    loc = (location or "").strip()
    if loc:
        if loc.lower().startswith("location:"):
            parts.append(loc)
        elif " " in loc and not (loc.startswith('"') and loc.endswith('"')):
            parts.append(f'location:"{loc}"')
        else:
            parts.append(f"location:{loc}")

    if min_followers and min_followers > 0:
        if "followers:" not in base.lower():
            parts.append(f"followers:>={min_followers}")

    joined = " ".join(parts).strip()
    if not joined:
        return "type:user followers:>=10"

    if "type:" not in joined.lower():
        joined = f"{joined} type:user"

    return joined
