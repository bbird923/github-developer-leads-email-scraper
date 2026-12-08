"""核心数据模型：运行配置、限流状态、候选开发者与最终数据集线索结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

VALID_MODES: tuple[str, ...] = (
    "repo_contributors",
    "search_users",
    "repo_stargazers",
)


@dataclass(frozen=True)
class RunConfig:
    """经过校验与边界限制的 Actor 运行配置。"""

    mode: str = "repo_contributors"
    repositories: tuple[str, ...] = ("fastapi/fastapi",)
    search_query: str = ""
    language: str = ""
    location: str = ""
    min_followers: int = 0
    max_leads: int = 15
    only_with_email: bool = False
    include_commit_emails: bool = True
    include_recent_committers: bool = True
    github_token: str = ""
    max_concurrency: int = 3

    @property
    def has_token(self) -> bool:
        return bool(self.github_token.strip())


@dataclass
class RateLimitState:
    """追踪 GitHub API 响应头中的实时限流与配额状态。"""

    limit: int | None = None
    remaining: int | None = None
    reset_at: int | None = None
    exhausted: bool = False
    last_status_code: int | None = None
    requests_made: int = 0

    def to_summary_dict(self) -> dict[str, Any]:
        reset_iso: str | None = None
        if self.reset_at:
            reset_iso = datetime.fromtimestamp(self.reset_at, tz=timezone.utc).isoformat()
        return {
            "limit": self.limit,
            "remaining": self.remaining,
            "resetAt": reset_iso,
            "exhausted": self.exhausted,
            "requestsMade": self.requests_made,
        }


@dataclass
class CandidateDeveloper:
    """从仓库贡献者、提交记录、stargazers 或用户搜索中发现的候选开发者。"""

    username: str
    source_mode: str
    source_repo: str | None = None
    contributions: int | None = None
    commit_emails: list[str] = field(default_factory=list)


@dataclass
class DeveloperLead:
    """富化后的结构化开发者线索，直接映射到 Apify Dataset Schema。"""

    username: str
    profile_url: str
    source_mode: str
    name: str | None = None
    profile_email: str | None = None
    commit_email: str | None = None
    all_emails: list[str] = field(default_factory=list)
    company: str | None = None
    company_domain: str | None = None
    location: str | None = None
    bio: str | None = None
    blog: str | None = None
    twitter_username: str | None = None
    twitter_url: str | None = None
    linkedin_url: str | None = None
    social_links: list[str] = field(default_factory=list)
    hireable: bool | None = None
    followers: int = 0
    following: int = 0
    public_repos: int = 0
    public_gists: int = 0
    contributions: int | None = None
    account_type: str = "User"
    created_at: str | None = None
    updated_at: str | None = None
    avatar_url: str | None = None
    source_repo: str | None = None
    scraped_at: str = field(
        default_factory=lambda: datetime.now(tz=timezone.utc).isoformat()
    )

    @property
    def primary_email(self) -> str | None:
        if self.profile_email:
            return self.profile_email
        if self.commit_email:
            return self.commit_email
        return self.all_emails[0] if self.all_emails else None

    @property
    def email_source(self) -> str | None:
        if self.profile_email and self.commit_email:
            if self.profile_email.lower() == self.commit_email.lower():
                return "profile+commit"
            return "profile"
        if self.profile_email:
            return "profile"
        if self.commit_email:
            return "commit"
        return None

    def to_dataset_item(self) -> dict[str, Any]:
        return {
            "username": self.username,
            "name": self.name,
            "email": self.primary_email,
            "emailSource": self.email_source,
            "profileEmail": self.profile_email,
            "commitEmail": self.commit_email,
            "allEmails": list(self.all_emails),
            "company": self.company,
            "companyDomain": self.company_domain,
            "location": self.location,
            "bio": self.bio,
            "blog": self.blog,
            "twitterUsername": self.twitter_username,
            "twitterUrl": self.twitter_url,
            "linkedinUrl": self.linkedin_url,
            "socialLinks": list(self.social_links),
            "hireable": self.hireable,
            "followers": self.followers,
            "following": self.following,
            "publicRepos": self.public_repos,
            "publicGists": self.public_gists,
            "contributions": self.contributions,
            "accountType": self.account_type,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "profileUrl": self.profile_url,
            "avatarUrl": self.avatar_url,
            "sourceMode": self.source_mode,
            "sourceRepo": self.source_repo,
            "scrapedAt": self.scraped_at,
        }
