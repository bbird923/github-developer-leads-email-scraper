# GitHub Developer Leads & Email Scraper (API-Only)

Fast, browserless GitHub developer lead and email scraper built on the official public GitHub REST API. Designed for B2B DevTools teams, technical recruiters, and open-source go-to-market teams that need clean developer contact data without brittle HTML scraping.

## Key Capabilities

- **Three discovery modes**
  - `repo_contributors` (default): Extracts top contributors and recent committers from one or more GitHub repositories (`owner/repo` or full GitHub URLs).
  - `search_users`: Searches GitHub developers by keywords, programming language (`language:python`), location (`location:"San Francisco"`), and minimum follower count.
  - `repo_stargazers`: Extracts stargazers from target or competitor repositories and enriches each profile.
- **Clean email discovery**
  - Separates `profileEmail` (public GitHub profile email) and `commitEmail` (public non-noreply email from repository commits and public `PushEvent` payloads).
  - Automatically filters out hidden GitHub addresses (`@users.noreply.github.com`), bot accounts, and placeholder domains.
  - Supports `onlyWithEmail` filtering to output only developers with a verified public email.
- **Social and company clue enrichment**
  - Extracts normalized website/blog URLs, X/Twitter handles and URLs, LinkedIn URLs, additional social links found in profile bios, company names, inferred company domains, location, `hireable` status, follower counts, and public repository counts.
- **Smart rate-limit protection**
  - Works out of the box without a GitHub token using the public 60 req/hr quota, with automatic concurrency capping and graceful stopping before hitting HTTP 403 errors.
  - Accepts an optional `githubToken` (public read-only Personal Access Token) to unlock 5,000 req/hr throughput for large runs.
- **Fair Pay-Per-Event (PPE) pricing**
  - Charges `1` `developer-lead-scraped` event per developer lead pushed to the dataset.

## Input Parameters

| Field | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `mode` | string | `repo_contributors` | Discovery mode: `repo_contributors`, `search_users`, or `repo_stargazers`. |
| `repositories` | array of strings | `["fastapi/fastapi"]` | Target repositories (`owner/repo` or full URL) for `repo_contributors` and `repo_stargazers`. |
| `searchQuery` | string | `""` | Free-text keywords or qualifiers for `search_users` mode. |
| `language` | string | `""` | Programming language filter for `search_users` (e.g. `python`, `rust`, `typescript`). |
| `location` | string | `""` | Location filter for `search_users` (e.g. `San Francisco`, `London`, `Berlin`). |
| `minFollowers` | integer | `0` | Minimum follower threshold applied to search queries and enriched profiles. |
| `maxLeads` | integer | `15` (prefill `10`) | Maximum number of unique developer leads to output (`1` to `1000`). |
| `onlyWithEmail` | boolean | `false` | If `true`, only output leads that have at least one non-noreply email. |
| `includeCommitEmails` | boolean | `true` | Extract non-noreply author emails from recent repository commits and public `PushEvent` payloads. |
| `includeRecentCommitters` | boolean | `true` | In `repo_contributors` mode, include recent commit authors alongside top contributors. |
| `githubToken` | string (secret) | `""` | Optional GitHub PAT to increase rate limits from 60 req/hr to 5,000 req/hr. |
| `maxConcurrency` | integer | `3` | Concurrent GitHub API requests (capped at `3` without a token, up to `10` with a token). |

## Example Input

### 1. Repository Contributors (No Token Required)

```json
{
    "mode": "repo_contributors",
    "repositories": ["fastapi/fastapi"],
    "maxLeads": 10,
    "includeCommitEmails": true,
    "onlyWithEmail": false
}
```

### 2. Targeted Developer Search

```json
{
    "mode": "search_users",
    "searchQuery": "machine learning",
    "language": "python",
    "location": "San Francisco",
    "minFollowers": 50,
    "maxLeads": 25,
    "onlyWithEmail": true
}
```

### 3. Competitor Repository Stargazers

```json
{
    "mode": "repo_stargazers",
    "repositories": ["https://github.com/pydantic/pydantic"],
    "minFollowers": 20,
    "maxLeads": 20
}
```

## Example Output Item

```json
{
    "username": "tiangolo",
    "name": "Sebastián Ramírez",
    "email": "tiangolo@gmail.com",
    "emailSource": "profile+commit",
    "profileEmail": "tiangolo@gmail.com",
    "commitEmail": "tiangolo@gmail.com",
    "allEmails": ["tiangolo@gmail.com"],
    "company": "FastAPI",
    "companyDomain": "tiangolo.com",
    "location": "Berlin, Germany",
    "bio": "Creator of FastAPI, Typer, SQLModel, Asyncer...",
    "blog": "https://tiangolo.com",
    "twitterUsername": "tiangolo",
    "twitterUrl": "https://x.com/tiangolo",
    "linkedinUrl": null,
    "socialLinks": ["https://x.com/tiangolo"],
    "hireable": null,
    "followers": 32500,
    "following": 18,
    "publicRepos": 120,
    "publicGists": 15,
    "contributions": 2400,
    "accountType": "User",
    "createdAt": "2015-07-07T20:10:00Z",
    "updatedAt": "2026-01-10T12:00:00Z",
    "profileUrl": "https://github.com/tiangolo",
    "avatarUrl": "https://avatars.githubusercontent.com/u/1326112?v=4",
    "sourceMode": "repo_contributors",
    "sourceRepo": "fastapi/fastapi",
    "scrapedAt": "2026-12-08T03:00:00+00:00"
}
```

## Local Development and Testing

```bash
python -m unittest discover -s tests -v
```

Run summary metrics (discovered candidates, enriched profiles, email yield, and live GitHub rate-limit status) are stored in the default Key-Value Store under the `SUMMARY` key.
