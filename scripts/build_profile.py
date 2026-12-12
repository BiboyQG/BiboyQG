#!/usr/bin/env python3
"""Generate dark/light SVG cards for Banghao Chi's GitHub profile."""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import html
import json
import math
import os
from pathlib import Path
import time
from typing import Any
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"
WAKATIME_STATS_URL = "https://wakatime.com/api/v1/users/current/stats/all_time"

IGNORED_WAKA_LANGUAGES = frozenset({
    "Other",
    "Text",
    "JSON",
    "YAML",
    "TOML",
    "INI",
    "CSV",
    "TSV",
    "Git Config",
    "Properties",
    "Log",
})

MONTH_NAMES = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass(frozen=True)
class LanguageStat:
    name: str
    seconds: float
    compact_time: str
    share_pct: float


@dataclass(frozen=True)
class WakaMetrics:
    filtered_total_compact: str
    languages: tuple[LanguageStat, ...]


@dataclass(frozen=True)
class ContributionDay:
    date: str
    count: int
    weekday: int


@dataclass(frozen=True)
class GitHubMetrics:
    login: str
    public_repos: int
    total_stars: int
    yearly_contributions: int
    yearly_commits: int
    yearly_prs: int
    wechat_mcp_stars: int
    top_repos: tuple[tuple[str, int], ...]
    weeks: tuple[tuple[ContributionDay, ...], ...]
    synced_date: str


@dataclass(frozen=True)
class ThemePalette:
    name: str
    bg_panel: str
    bg_header: str
    bg_inset: str
    bg_tile: str
    border: str
    border_subtle: str
    text_primary: str
    text_secondary: str
    text_muted: str
    orange: str
    orange_soft: str
    cyan: str
    cyan_soft: str
    emerald: str
    emerald_soft: str
    purple: str
    amber: str
    court_fill: str
    court_line: str
    track_bg: str
    city_levels: tuple[str, str, str, str, str]
    city_stroke: str


DARK_THEME = ThemePalette(
    name="dark",
    bg_panel="#161b22",
    bg_header="#0d1117",
    bg_inset="#0d1117",
    bg_tile="#161b22",
    border="#30363d",
    border_subtle="#21262d",
    text_primary="#e6edf3",
    text_secondary="#8b949e",
    text_muted="#6e7681",
    orange="#ff6b35",
    orange_soft="#3b1d14",
    cyan="#38bdf8",
    cyan_soft="#102a3c",
    emerald="#3fb950",
    emerald_soft="#122d1f",
    purple="#d2a8ff",
    amber="#f2cc60",
    court_fill="#111923",
    court_line="#263547",
    track_bg="#21262d",
    city_levels=("#161b22", "#123447", "#0d6387", "#c94a24", "#ff6b35"),
    city_stroke="#262c36",
)

LIGHT_THEME = ThemePalette(
    name="light",
    bg_panel="#f6f8fa",
    bg_header="#eef2f6",
    bg_inset="#ffffff",
    bg_tile="#f6f8fa",
    border="#d0d7de",
    border_subtle="#e5e9ef",
    text_primary="#1f2328",
    text_secondary="#57606a",
    text_muted="#6e7781",
    orange="#e04819",
    orange_soft="#fff0eb",
    cyan="#0284c7",
    cyan_soft="#e0f2fe",
    emerald="#1a7f37",
    emerald_soft="#dafbe1",
    purple="#8250df",
    amber="#9a6700",
    court_fill="#f0f6fc",
    court_line="#cbd5e1",
    track_bg="#eaeef2",
    city_levels=("#ebedf0", "#bae6fd", "#38bdf8", "#f97316", "#d94317"),
    city_stroke="#dce1e7",
)

LANG_COLOR_SLOTS = ("orange", "cyan", "purple", "emerald", "amber", "cyan")


def format_compact_duration(seconds: float) -> str:
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError(f"Invalid duration seconds: {seconds!r}")
    total_minutes = int(round(seconds / 60.0))
    hours, minutes = divmod(total_minutes, 60)
    if hours > 0:
        return f"{hours:,}h {minutes:02d}m"
    return f"{minutes}m"


def parse_waka_payload(payload: dict[str, Any], max_languages: int = 6) -> WakaMetrics:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        raise ValueError("WakaTime payload missing 'data' object")
    data = payload["data"]
    raw_langs = data.get("languages")
    if not isinstance(raw_langs, list) or not raw_langs:
        raise ValueError("WakaTime payload contains no language entries")

    filtered: list[tuple[str, float]] = []
    for item in raw_langs:
        if not isinstance(item, dict):
            raise ValueError("WakaTime language entry must be a JSON object")
        name = str(item.get("name", "")).strip()
        if not name or name in IGNORED_WAKA_LANGUAGES:
            continue
        seconds = float(item["total_seconds"])
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError(f"Invalid total_seconds for {name}: {seconds!r}")
        if seconds > 0:
            filtered.append((name, seconds))

    if not filtered:
        raise ValueError("No non-ignored WakaTime languages with positive duration")

    filtered.sort(key=lambda pair: pair[1], reverse=True)
    filtered_total_seconds = sum(sec for _, sec in filtered)
    if not math.isfinite(filtered_total_seconds) or filtered_total_seconds <= 0:
        raise ValueError("Filtered total WakaTime seconds must be positive")

    selected = filtered[:max_languages]
    stats = tuple(
        LanguageStat(
            name=name,
            seconds=sec,
            compact_time=format_compact_duration(sec),
            share_pct=(sec / filtered_total_seconds) * 100.0,
        )
        for name, sec in selected
    )
    return WakaMetrics(
        filtered_total_compact=format_compact_duration(filtered_total_seconds),
        languages=stats,
    )


def fetch_waka_metrics(
    api_token: str,
    url: str = WAKATIME_STATS_URL,
    max_attempts: int = 4,
    retry_delay_seconds: float = 15.0,
) -> WakaMetrics:
    token = api_token.strip()
    if not token:
        raise ValueError("WAKATIME_API_KEY is empty")
    if token.lower().startswith("bearer "):
        auth_header = f"Bearer {token[7:].strip()}"
    else:
        encoded = base64.b64encode(token.encode("utf-8")).decode("ascii")
        auth_header = f"Basic {encoded}"
    headers = {
        "Authorization": auth_header,
        "Accept": "application/json",
        "User-Agent": "BiboyQG-Profile-SVG-Builder/1.0",
    }

    last_payload: dict[str, Any] | None = None
    for attempt in range(1, max_attempts + 1):
        req = urllib.request.Request(url=url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                status = resp.status
                body = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:300]
                code = exc.code
            finally:
                exc.close()
            if code in (502, 503, 504) and attempt < max_attempts:
                time.sleep(retry_delay_seconds * attempt)
                continue
            raise RuntimeError(
                f"WakaTime API failed with HTTP {code}: {err_body}"
            ) from exc

        if status == 202:
            if attempt < max_attempts:
                time.sleep(retry_delay_seconds * attempt)
                continue
            raise RuntimeError("WakaTime API still returning 202 Accepted after retries")

        payload = json.loads(body)

        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, dict) and data.get("is_up_to_date") is False and attempt < min(3, max_attempts):
            last_payload = payload
            time.sleep(retry_delay_seconds)
            continue

        return parse_waka_payload(payload)

    if last_payload is not None:
        return parse_waka_payload(last_payload)
    raise RuntimeError("Exhausted WakaTime fetch attempts without a valid payload")


GITHUB_QUERY = """
query($login: String!, $cursor: String, $includeCalendar: Boolean!) {
  user(login: $login) {
    login
    repositories(
      first: 100
      after: $cursor
      ownerAffiliations: OWNER
      isFork: false
      privacy: PUBLIC
      orderBy: {field: STARGAZERS, direction: DESC}
    ) {
      totalCount
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        name
        stargazerCount
      }
    }
    contributionsCollection @include(if: $includeCalendar) {
      totalCommitContributions
      totalPullRequestContributions
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays {
            contributionCount
            date
            weekday
          }
        }
      }
    }
  }
}
"""


def _graphql_post(token: str, query: str, variables: dict[str, Any]) -> dict[str, Any]:
    body = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    req = urllib.request.Request(
        url=GITHUB_GRAPHQL_URL,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "BiboyQG-Profile-SVG-Builder/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
            code = exc.code
        finally:
            exc.close()
        raise RuntimeError(f"GitHub GraphQL failed with HTTP {code}: {err_body}") from exc
    if payload.get("errors"):
        raise RuntimeError(f"GitHub GraphQL error: {payload['errors']}")
    return payload


def parse_github_pages(
    pages: list[dict[str, Any]],
    synced_date: str,
) -> GitHubMetrics:
    if not pages:
        raise ValueError("GitHub GraphQL pages list cannot be empty")

    first_user = pages[0].get("data", {}).get("user")
    if not isinstance(first_user, dict):
        raise ValueError("GitHub GraphQL response missing data.user")

    login = str(first_user["login"])
    public_repos = int(first_user["repositories"]["totalCount"])
    repos: list[tuple[str, int]] = []
    for page in pages:
        user_obj = page["data"]["user"]
        for node in user_obj["repositories"]["nodes"]:
            if not isinstance(node, dict):
                continue
            stars = int(node["stargazerCount"])
            if stars < 0:
                raise ValueError(f"Negative star count for {node.get('name')}")
            repos.append((str(node["name"]), stars))

    repos.sort(key=lambda pair: pair[1], reverse=True)
    total_stars = sum(stars for _, stars in repos)
    wechat_stars = next((stars for name, stars in repos if name.lower() == "wechat-mcp"), 0)

    cc = first_user["contributionsCollection"]
    yearly_commits = int(cc["totalCommitContributions"])
    yearly_prs = int(cc["totalPullRequestContributions"])
    cal = cc["contributionCalendar"]
    yearly_contributions = int(cal["totalContributions"])

    if min(public_repos, total_stars, yearly_commits, yearly_prs, yearly_contributions) < 0:
        raise ValueError("GitHub metrics must be non-negative")

    raw_weeks = cal["weeks"]
    if not isinstance(raw_weeks, list) or not raw_weeks:
        raise ValueError("GitHub contributionCalendar.weeks is empty")

    parsed_weeks: list[tuple[ContributionDay, ...]] = []
    for wk in raw_weeks[-53:]:
        days_list: list[ContributionDay] = []
        for day in wk["contributionDays"]:
            count = int(day["contributionCount"])
            weekday = int(day["weekday"])
            if count < 0 or not (0 <= weekday <= 6):
                raise ValueError(f"Invalid contribution day entry: {day!r}")
            days_list.append(ContributionDay(date=str(day["date"]), count=count, weekday=weekday))
        if days_list:
            parsed_weeks.append(tuple(days_list))

    if not parsed_weeks:
        raise ValueError("No valid contribution weeks parsed")

    return GitHubMetrics(
        login=login,
        public_repos=public_repos,
        total_stars=total_stars,
        yearly_contributions=yearly_contributions,
        yearly_commits=yearly_commits,
        yearly_prs=yearly_prs,
        wechat_mcp_stars=wechat_stars,
        top_repos=tuple(repos[:3]),
        weeks=tuple(parsed_weeks),
        synced_date=synced_date,
    )


def fetch_github_metrics(login: str, token: str, synced_date: str) -> GitHubMetrics:
    clean_token = token.strip()
    if not clean_token:
        raise ValueError("GITHUB_TOKEN is empty")

    pages: list[dict[str, Any]] = []
    cursor: str | None = None
    include_calendar = True
    while True:
        payload = _graphql_post(
            clean_token,
            GITHUB_QUERY,
            {"login": login, "cursor": cursor, "includeCalendar": include_calendar},
        )
        pages.append(payload)
        page_info = payload["data"]["user"]["repositories"]["pageInfo"]
        if not page_info["hasNextPage"]:
            break
        cursor = page_info["endCursor"]
        include_calendar = False

    return parse_github_pages(pages, synced_date=synced_date)


def _esc(value: str) -> str:
    return html.escape(value, quote=True)


def render_hero_svg(gh: GitHubMetrics, theme: ThemePalette) -> str:
    wechat_comment = (
        f"// {gh.wechat_mcp_stars:,}+ stars · macOS agent"
        if gh.wechat_mcp_stars > 0
        else "// macOS WeChat MCP server"
    )
    stars_label = f"{gh.total_stars:,} stars"
    repos_label = f"{gh.public_repos} repos"
    contribs_label = f"{gh.yearly_contributions:,} / yr"

    waypoints = (
        (68, "XJTLU CS", False),
        (194, "UIUC Math", False),
        (332, "NCSA · SSAI", False),
        (468, "UIUC Siebel CS", True),
    )
    waypoint_nodes: list[str] = []
    for wx, wlabel, is_active in waypoints:
        fill = theme.orange if is_active else theme.bg_panel
        stroke = theme.orange if is_active else theme.cyan
        weight = "700" if is_active else "500"
        text_color = theme.text_primary if is_active else theme.text_secondary
        ring = (
            f'<circle cx="{wx}" cy="206" r="7" fill="{theme.orange}" opacity="0.22"/>'
            if is_active
            else ""
        )
        waypoint_nodes.append(
            f"{ring}"
            f'<circle cx="{wx}" cy="206" r="3.6" fill="{fill}" stroke="{stroke}" stroke-width="1.8"/>'
            f'<text x="{wx}" y="224" text-anchor="middle" class="mono" font-size="9.5" '
            f'font-weight="{weight}" fill="{text_color}">{_esc(wlabel)}</text>'
        )

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="860" height="248" viewBox="0 0 860 248" role="img" aria-label="Banghao Chi — chi router and multi-turn RL rally">
  <defs>
    <linearGradient id="top-accent-{theme.name}" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{theme.orange}"/>
      <stop offset="55%" stop-color="{theme.cyan}"/>
      <stop offset="100%" stop-color="{theme.emerald}"/>
    </linearGradient>
    <style>
      .sans {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif; }}
      .mono {{ font-family: ui-monospace, SFMono-Regular, 'SF Mono', Menlo, Consolas, 'Liberation Mono', monospace; }}
      @keyframes cursor-blink {{
        0%, 46% {{ opacity: 1; }}
        50%, 96% {{ opacity: 0; }}
        100% {{ opacity: 1; }}
      }}
      @keyframes status-pulse {{
        0%, 100% {{ opacity: 0.95; }}
        50% {{ opacity: 0.35; }}
      }}
      @keyframes paddle-left {{
        0%, 100% {{ transform: translateY(0px); }}
        25% {{ transform: translateY(18px); }}
        50% {{ transform: translateY(36px); }}
        75% {{ transform: translateY(14px); }}
      }}
      @keyframes paddle-right {{
        0%, 100% {{ transform: translateY(16px); }}
        25% {{ transform: translateY(38px); }}
        50% {{ transform: translateY(18px); }}
        75% {{ transform: translateY(-2px); }}
      }}
      @keyframes ball-rally {{
        0%, 100% {{ transform: translate(0px, 0px); }}
        25% {{ transform: translate(172px, 38px); }}
        50% {{ transform: translate(0px, 36px); }}
        75% {{ transform: translate(172px, -2px); }}
      }}
      @keyframes walk-journey {{
        0% {{ transform: translateX(0px); opacity: 0.25; }}
        10% {{ opacity: 1; }}
        88% {{ transform: translateX(400px); opacity: 1; }}
        100% {{ transform: translateX(400px); opacity: 0.0; }}
      }}
      .cursor {{ animation: cursor-blink 1.15s steps(1, end) infinite; }}
      .live-dot {{ animation: status-pulse 2.2s ease-in-out infinite; }}
      .p-left {{ animation: paddle-left 4.4s ease-in-out infinite; }}
      .p-right {{ animation: paddle-right 4.4s ease-in-out infinite; }}
      .ball {{ animation: ball-rally 4.4s linear infinite; }}
      .walker {{ animation: walk-journey 7.5s ease-in-out infinite; }}
      @media (prefers-reduced-motion: reduce) {{
        .cursor, .live-dot, .p-left, .p-right, .ball, .walker {{ animation: none !important; }}
      }}
    </style>
  </defs>

  <rect x="1" y="1" width="858" height="246" rx="14" fill="{theme.bg_panel}" stroke="{theme.border}" stroke-width="1"/>
  <rect x="14" y="1" width="832" height="2.5" rx="1.25" fill="url(#top-accent-{theme.name})"/>

  <!-- Top Terminal Chrome -->
  <circle cx="22" cy="19" r="5" fill="#ff5f56"/>
  <circle cx="38" cy="19" r="5" fill="#ffbd2e"/>
  <circle cx="54" cy="19" r="5" fill="#27c93f"/>
  <text x="74" y="23" class="mono" font-size="11.5" font-weight="600" fill="{theme.text_primary}">chi://banghao.chi</text>
  <text x="202" y="23" class="mono" font-size="11" fill="{theme.text_secondary}">:: go-chi/v5 · uiuc-siebel-cs · ml-systems &amp; agentic-rl</text>

  <rect x="726" y="8" width="118" height="22" rx="11" fill="{theme.emerald_soft}" stroke="{theme.border_subtle}" stroke-width="1"/>
  <circle cx="740" cy="19" r="3.8" fill="{theme.emerald}" class="live-dot"/>
  <text x="751" y="22.5" class="mono" font-size="10.5" font-weight="700" fill="{theme.emerald}">200 SERVING</text>
  <line x1="1" y1="36" x2="859" y2="36" stroke="{theme.border}" stroke-width="1"/>

  <!-- Left Code Card: chi.NewRouter() -->
  <rect x="16" y="46" width="518" height="140" rx="10" fill="{theme.bg_inset}" stroke="{theme.border_subtle}" stroke-width="1"/>

  <g class="mono" font-size="11.5">
    <text x="28" y="68" fill="{theme.text_muted}">01</text>
    <text x="52" y="68" fill="{theme.text_primary}">r := <tspan fill="{theme.cyan}" font-weight="600">chi.NewRouter</tspan>() <tspan fill="{theme.text_muted}">// surname == Go router ;)</tspan></text>

    <text x="28" y="88" fill="{theme.text_muted}">02</text>
    <text x="52" y="88" fill="{theme.text_primary}">r.<tspan fill="{theme.purple}">Use</tspan>(uiuc.<tspan fill="{theme.orange}">SiebelCS</tspan>(<tspan fill="{theme.emerald}">"M.S."</tspan>), lab.<tspan fill="{theme.cyan}">MinjiaZhang</tspan>)</text>

    <text x="28" y="108" fill="{theme.text_muted}">03</text>
    <text x="52" y="108" fill="{theme.text_primary}">r.<tspan fill="{theme.purple}">Mount</tspan>(<tspan fill="{theme.emerald}">"/sys"</tspan>, Serve(<tspan fill="{theme.amber}">"vLLM"</tspan>, <tspan fill="{theme.amber}">"SGLang"</tspan>, <tspan fill="{theme.amber}">"CUDA"</tspan>))</text>

    <text x="28" y="128" fill="{theme.text_muted}">04</text>
    <text x="52" y="128" fill="{theme.text_primary}">r.<tspan fill="{theme.purple}">Mount</tspan>(<tspan fill="{theme.emerald}">"/rl"</tspan>,  Train(<tspan fill="{theme.amber}">"verl"</tspan>, <tspan fill="{theme.amber}">"Spreadsheet-RL"</tspan>))</text>

    <text x="28" y="148" fill="{theme.text_muted}">05</text>
    <text x="52" y="148" fill="{theme.text_primary}">r.<tspan fill="{theme.purple}">Post</tspan>(<tspan fill="{theme.emerald}">"/mcp"</tspan>,  WeChatMCP()) <tspan fill="{theme.text_muted}">{_esc(wechat_comment)}</tspan></text>

    <text x="28" y="168" fill="{theme.text_muted}">06</text>
    <text x="52" y="168" fill="{theme.text_primary}">r.<tspan fill="{theme.purple}">Get</tspan>(<tspan fill="{theme.emerald}">"/afk"</tspan>,   StreetWalk(<tspan fill="{theme.amber}">"Urbana"</tspan>), PingPong())<tspan fill="{theme.orange}" class="cursor"> █</tspan></text>
  </g>

  <!-- Street-Walk Academic Waypoints -->
  <rect x="16" y="194" width="518" height="40" rx="10" fill="{theme.bg_inset}" stroke="{theme.border_subtle}" stroke-width="1"/>
  <line x1="68" y1="206" x2="468" y2="206" stroke="{theme.border}" stroke-width="1.5" stroke-dasharray="4 4"/>
  <circle cx="68" cy="206" r="3.8" fill="{theme.cyan}" class="walker"/>
  {"".join(waypoint_nodes)}

  <!-- Right Arena Card: MULTI-TURN RALLY (POLICY vs TOOLS) -->
  <rect x="546" y="46" width="298" height="188" rx="10" fill="{theme.bg_inset}" stroke="{theme.border_subtle}" stroke-width="1"/>
  <text x="562" y="65" class="mono" font-size="11" font-weight="700" fill="{theme.text_primary}">MULTI-TURN RALLY</text>
  <rect x="742" y="52" width="88" height="18" rx="9" fill="{theme.orange_soft}"/>
  <text x="786" y="64.5" text-anchor="middle" class="mono" font-size="9.5" font-weight="700" fill="{theme.orange}">GRPO :: MCP</text>

  <!-- Table Tennis Court -->
  <rect x="562" y="75" width="266" height="112" rx="8" fill="{theme.court_fill}" stroke="{theme.court_line}" stroke-width="1.2"/>
  <line x1="574" y1="131" x2="816" y2="131" stroke="{theme.court_line}" stroke-width="1"/>
  <line x1="695" y1="81" x2="695" y2="181" stroke="{theme.text_muted}" stroke-width="1.4" stroke-dasharray="3 3"/>

  <text x="576" y="90" class="mono" font-size="9.5" font-weight="700" fill="{theme.orange}">POLICY</text>
  <text x="814" y="90" text-anchor="end" class="mono" font-size="9.5" font-weight="700" fill="{theme.cyan}">ENV / TOOLS</text>
  <rect x="664" y="123" width="62" height="15" rx="4" fill="{theme.bg_inset}" stroke="{theme.court_line}" stroke-width="0.8"/>
  <text x="695" y="133.5" text-anchor="middle" class="mono" font-size="8.5" font-weight="600" fill="{theme.text_secondary}">MCP · KV</text>

  <!-- Synchronized Paddles & Ping-Pong Ball -->
  <rect x="596" y="98" width="6" height="26" rx="3" fill="{theme.orange}" class="p-left"/>
  <rect x="788" y="98" width="6" height="26" rx="3" fill="{theme.cyan}" class="p-right"/>
  <g class="ball">
    <circle cx="609" cy="111" r="7.5" fill="{theme.orange}" opacity="0.18"/>
    <circle cx="609" cy="111" r="4.2" fill="{theme.amber}" stroke="{theme.orange}" stroke-width="1.2"/>
  </g>

  <!-- Bottom Live GitHub Quick-Stats inside Right Card -->
  <rect x="562" y="196" width="84" height="26" rx="6" fill="{theme.bg_tile}" stroke="{theme.border_subtle}" stroke-width="1"/>
  <text x="604" y="212.5" text-anchor="middle" class="mono" font-size="10.5" font-weight="700" fill="{theme.orange}">{_esc(stars_label)}</text>

  <rect x="653" y="196" width="84" height="26" rx="6" fill="{theme.bg_tile}" stroke="{theme.border_subtle}" stroke-width="1"/>
  <text x="695" y="212.5" text-anchor="middle" class="mono" font-size="10.5" font-weight="600" fill="{theme.cyan}">{_esc(repos_label)}</text>

  <rect x="744" y="196" width="84" height="26" rx="6" fill="{theme.bg_tile}" stroke="{theme.border_subtle}" stroke-width="1"/>
  <text x="786" y="212.5" text-anchor="middle" class="mono" font-size="10.5" font-weight="600" fill="{theme.emerald}">{_esc(contribs_label)}</text>
</svg>
"""
    ET.fromstring(svg)
    return svg


def _compute_city_thresholds(counts: list[int]) -> tuple[int, int, int]:
    positive = sorted(c for c in counts if c > 0)
    if not positive:
        return (1, 2, 3)

    def _pct(p: float) -> int:
        idx = min(len(positive) - 1, max(0, int(round((len(positive) - 1) * p))))
        return positive[idx]

    q1 = max(1, _pct(0.35))
    q2 = max(q1 + 1, _pct(0.68))
    q3 = max(q2 + 1, _pct(0.88))
    return (q1, q2, q3)


def _city_level(count: int, thresholds: tuple[int, int, int]) -> int:
    if count <= 0:
        return 0
    q1, q2, q3 = thresholds
    if count <= q1:
        return 1
    if count <= q2:
        return 2
    if count <= q3:
        return 3
    return 4


def _smooth_route_path(points: list[tuple[float, float]]) -> str:
    if not points:
        return ""
    if len(points) == 1:
        x, y = points[0]
        return f"M {x:.1f} {y:.1f}"
    parts = [f"M {points[0][0]:.1f} {points[0][1]:.1f}"]
    for i in range(len(points) - 1):
        x0, y0 = points[i]
        x1, y1 = points[i + 1]
        mx = (x0 + x1) / 2.0
        parts.append(f"C {mx:.1f} {y0:.1f}, {mx:.1f} {y1:.1f}, {x1:.1f} {y1:.1f}")
    return " ".join(parts)


def render_telemetry_svg(waka: WakaMetrics, gh: GitHubMetrics, theme: ThemePalette) -> str:
    # 1. WakaTime language bars (up to 6 rows)
    max_lang_sec = max(lang.seconds for lang in waka.languages)
    lang_rows: list[str] = []
    for idx, lang in enumerate(waka.languages[:6]):
        row_y = 84 + idx * 20
        slot_attr = LANG_COLOR_SLOTS[idx % len(LANG_COLOR_SLOTS)]
        bar_color = getattr(theme, slot_attr)
        bar_w = max(5, int(round(168.0 * (lang.seconds / max_lang_sec))))
        label = lang.name if len(lang.name) <= 10 else lang.name[:9] + "…"
        lang_rows.append(
            f'<text x="30" y="{row_y}" class="mono" font-size="11" font-weight="600" fill="{theme.text_primary}">{_esc(label)}</text>'
            f'<rect x="110" y="{row_y - 8}" width="168" height="7.5" rx="3.75" fill="{theme.track_bg}"/>'
            f'<rect x="110" y="{row_y - 8}" width="{bar_w}" height="7.5" rx="3.75" fill="{bar_color}"/>'
            f'<text x="352" y="{row_y}" text-anchor="end" class="mono" font-size="10.5" fill="{theme.text_primary}">{_esc(lang.compact_time)}</text>'
            f'<text x="408" y="{row_y}" text-anchor="end" class="mono" font-size="10.5" fill="{theme.text_secondary}">{lang.share_pct:4.1f}%</text>'
        )

    # 2. 26-week throughput sparkline
    weekly_totals = [sum(d.count for d in wk) for wk in gh.weeks[-26:]]
    if not weekly_totals:
        weekly_totals = [0]
    peak_weekly = max(weekly_totals)
    spark_x0, spark_x1 = 454.0, 826.0
    spark_y_top, spark_y_bot = 142.0, 180.0
    n_pts = len(weekly_totals)
    coords: list[tuple[float, float]] = []
    for i, total in enumerate(weekly_totals):
        px = spark_x0 if n_pts == 1 else spark_x0 + (spark_x1 - spark_x0) * (i / (n_pts - 1))
        norm = (total / peak_weekly) if peak_weekly > 0 else 0.0
        py = spark_y_bot - norm * (spark_y_bot - spark_y_top)
        coords.append((px, py))

    poly_points = " ".join(f"{px:.1f},{py:.1f}" for px, py in coords)
    area_points = (
        f"{coords[0][0]:.1f},{spark_y_bot:.1f} "
        + poly_points
        + f" {coords[-1][0]:.1f},{spark_y_bot:.1f}"
    )
    last_x, last_y = coords[-1]
    top_repos_summary = " · ".join(f"{name} ({stars})" for name, stars in gh.top_repos[:3])
    if len(top_repos_summary) > 46:
        top_repos_summary = top_repos_summary[:45] + "…"

    # 3. 53-week Street-Walk City Blocks grid + peak walking route
    all_day_counts = [d.count for wk in gh.weeks for d in wk]
    thresholds = _compute_city_thresholds(all_day_counts)

    grid_x0 = 66
    grid_y0 = 254
    pitch_x = 14
    pitch_y = 10
    cell_w = 11
    cell_h = 8

    city_cells: list[str] = []
    month_labels: list[str] = []
    prev_month: int | None = None
    last_label_col = -99

    for col_idx, wk in enumerate(gh.weeks):
        col_x = grid_x0 + col_idx * pitch_x
        first_day_date = wk[0].date
        if len(first_day_date) >= 7:
            month_num = int(first_day_date[5:7])
            if month_num != prev_month:
                prev_month = month_num
                if col_idx - last_label_col >= 3:
                    m_name = MONTH_NAMES[month_num - 1]
                    month_labels.append(
                        f'<text x="{col_x}" y="248" class="mono" font-size="9" fill="{theme.text_muted}">{m_name}</text>'
                    )
                    last_label_col = col_idx

        for day in wk:
            row_y = grid_y0 + day.weekday * pitch_y
            lvl = _city_level(day.count, thresholds)
            fill = theme.city_levels[lvl]
            city_cells.append(
                f'<rect x="{col_x}" y="{row_y}" width="{cell_w}" height="{cell_h}" rx="2" '
                f'fill="{fill}" stroke="{theme.city_stroke}" stroke-width="0.6"/>'
            )

    # Build smooth peak waypoints every 5 weeks for the street-walk trail
    route_pts: list[tuple[float, float]] = []
    num_weeks = len(gh.weeks)
    stride = 5
    for start in range(0, num_weeks, stride):
        chunk = gh.weeks[start : start + stride]
        best_col = start
        best_weekday = 3
        best_cnt = -1
        for offset, wk in enumerate(chunk):
            for day in wk:
                if day.count > best_cnt:
                    best_cnt = day.count
                    best_col = start + offset
                    best_weekday = day.weekday
        cx = grid_x0 + best_col * pitch_x + cell_w / 2.0
        cy = grid_y0 + best_weekday * pitch_y + cell_h / 2.0
        route_pts.append((cx, cy))

    # Ensure final week is anchored on the trail
    if num_weeks > 0:
        final_wk = gh.weeks[-1]
        final_best = max(final_wk, key=lambda d: d.count)
        fx = grid_x0 + (num_weeks - 1) * pitch_x + cell_w / 2.0
        fy = grid_y0 + final_best.weekday * pitch_y + cell_h / 2.0
        if not route_pts or abs(route_pts[-1][0] - fx) > 10.0:
            route_pts.append((fx, fy))

    route_d = _smooth_route_path(route_pts)
    waypoint_dots = "".join(
        f'<circle cx="{px:.1f}" cy="{py:.1f}" r="1.9" fill="{theme.amber}" opacity="0.9"/>'
        for px, py in route_pts[:-1]
    )
    end_rx, end_ry = route_pts[-1] if route_pts else (float(grid_x0), float(grid_y0))

    legend_boxes = "".join(
        f'<rect x="{738 + i * 13}" y="225" width="10" height="8" rx="2" fill="{theme.city_levels[i]}" stroke="{theme.city_stroke}" stroke-width="0.6"/>'
        for i in range(5)
    )

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="860" height="344" viewBox="0 0 860 344" role="img" aria-label="chi-top coding telemetry and 53-week street-walk contribution map">
  <defs>
    <linearGradient id="spark-fill-{theme.name}" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="{theme.cyan}" stop-opacity="0.30"/>
      <stop offset="100%" stop-color="{theme.cyan}" stop-opacity="0.02"/>
    </linearGradient>
    <style>
      .sans {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif; }}
      .mono {{ font-family: ui-monospace, SFMono-Regular, 'SF Mono', Menlo, Consolas, 'Liberation Mono', monospace; }}
      @keyframes beacon-pulse {{
        0%, 100% {{ opacity: 0.95; }}
        50% {{ opacity: 0.30; }}
      }}
      @keyframes trail-flow {{
        from {{ stroke-dashoffset: 28; }}
        to {{ stroke-dashoffset: 0; }}
      }}
      .beacon {{ animation: beacon-pulse 2.4s ease-in-out infinite; }}
      .trail {{ animation: trail-flow 2.8s linear infinite; }}
      @media (prefers-reduced-motion: reduce) {{
        .beacon, .trail {{ animation: none !important; }}
      }}
    </style>
  </defs>

  <rect x="1" y="1" width="858" height="342" rx="14" fill="{theme.bg_panel}" stroke="{theme.border}" stroke-width="1"/>

  <!-- Header Bar -->
  <text x="20" y="22" class="mono" font-size="11.5" font-weight="700" fill="{theme.text_primary}">&gt; chi-top :: coding telemetry &amp; 53-week street-walk map</text>
  <text x="840" y="22" text-anchor="end" class="mono" font-size="10.5" fill="{theme.text_secondary}">wakatime + github graphql · synced {_esc(gh.synced_date)} UTC</text>
  <line x1="1" y1="34" x2="859" y2="34" stroke="{theme.border}" stroke-width="1"/>

  <!-- Left Card: WakaTime Languages -->
  <rect x="16" y="44" width="406" height="164" rx="10" fill="{theme.bg_inset}" stroke="{theme.border_subtle}" stroke-width="1"/>
  <text x="30" y="63" class="mono" font-size="10.5" font-weight="700" fill="{theme.orange}">WAKATIME · CODE &amp; RESEARCH</text>
  <text x="408" y="63" text-anchor="end" class="mono" font-size="10" fill="{theme.text_secondary}">{_esc(waka.filtered_total_compact)} tracked</text>
  {"".join(lang_rows)}

  <!-- Right Card: GitHub Live Runtime -->
  <rect x="438" y="44" width="406" height="164" rx="10" fill="{theme.bg_inset}" stroke="{theme.border_subtle}" stroke-width="1"/>
  <text x="454" y="63" class="mono" font-size="10.5" font-weight="700" fill="{theme.cyan}">GITHUB · RUNTIME METRICS</text>
  <text x="828" y="63" text-anchor="end" class="mono" font-size="10" fill="{theme.text_secondary}">@{_esc(gh.login)}</text>

  <!-- 3 KPI Tiles -->
  <rect x="454" y="72" width="118" height="44" rx="7" fill="{theme.bg_tile}" stroke="{theme.border_subtle}" stroke-width="1"/>
  <text x="464" y="87" class="mono" font-size="9" fill="{theme.text_secondary}">TOTAL STARS</text>
  <polygon points="470,96.5 471.6,100.1 475.5,100.5 472.6,103.1 473.4,106.9 470,104.9 466.6,106.9 467.4,103.1 464.5,100.5 468.4,100.1" fill="{theme.orange}"/>
  <text x="480" y="107" class="mono" font-size="14" font-weight="700" fill="{theme.orange}">{gh.total_stars:,}</text>

  <rect x="582" y="72" width="118" height="44" rx="7" fill="{theme.bg_tile}" stroke="{theme.border_subtle}" stroke-width="1"/>
  <text x="592" y="87" class="mono" font-size="9" fill="{theme.text_secondary}">1Y ACTIVITY</text>
  <text x="592" y="107" class="mono" font-size="14" font-weight="700" fill="{theme.cyan}">{gh.yearly_contributions:,}</text>

  <rect x="710" y="72" width="118" height="44" rx="7" fill="{theme.bg_tile}" stroke="{theme.border_subtle}" stroke-width="1"/>
  <text x="720" y="87" class="mono" font-size="9" fill="{theme.text_secondary}">COMMITS / PRS</text>
  <text x="720" y="107" class="mono" font-size="13.5" font-weight="700" fill="{theme.emerald}">{gh.yearly_commits:,} / {gh.yearly_prs}</text>

  <!-- 26-Week Sparkline -->
  <text x="454" y="132" class="mono" font-size="9.5" fill="{theme.text_secondary}">26w throughput</text>
  <text x="828" y="132" text-anchor="end" class="mono" font-size="9.5" fill="{theme.text_muted}">peak {peak_weekly}/wk</text>
  <line x1="454" y1="180" x2="826" y2="180" stroke="{theme.border_subtle}" stroke-width="1"/>
  <polygon points="{area_points}" fill="url(#spark-fill-{theme.name})"/>
  <polyline points="{poly_points}" fill="none" stroke="{theme.cyan}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
  <circle cx="{last_x:.1f}" cy="{last_y:.1f}" r="3.2" fill="{theme.orange}"/>

  <text x="454" y="197" class="mono" font-size="9.5" fill="{theme.text_secondary}">top stars: {_esc(top_repos_summary)}</text>

  <!-- Bottom Card: 53-Week Street-Walk City Blocks -->
  <rect x="16" y="216" width="828" height="116" rx="10" fill="{theme.bg_inset}" stroke="{theme.border_subtle}" stroke-width="1"/>
  <text x="30" y="233" class="mono" font-size="10.5" font-weight="700" fill="{theme.text_primary}">STREET-WALK · 53-WEEK CONTRIBUTION CITY BLOCKS</text>
  <text x="706" y="233" class="mono" font-size="9.5" fill="{theme.text_muted}">Less</text>
  {legend_boxes}
  <text x="808" y="233" class="mono" font-size="9.5" fill="{theme.text_muted}">More</text>

  <!-- Day-of-week labels -->
  <text x="30" y="271" class="mono" font-size="9" fill="{theme.text_muted}">Mon</text>
  <text x="30" y="291" class="mono" font-size="9" fill="{theme.text_muted}">Wed</text>
  <text x="30" y="311" class="mono" font-size="9" fill="{theme.text_muted}">Fri</text>

  {"".join(month_labels)}
  {"".join(city_cells)}

  <!-- Peak Street-Walk Trail -->
  <path d="{route_d}" fill="none" stroke="{theme.amber}" stroke-width="1.5" stroke-dasharray="4 3" stroke-linecap="round" opacity="0.88" class="trail"/>
  {waypoint_dots}
  <circle cx="{end_rx:.1f}" cy="{end_ry:.1f}" r="5.5" fill="{theme.orange}" opacity="0.28" class="beacon"/>
  <circle cx="{end_rx:.1f}" cy="{end_ry:.1f}" r="2.6" fill="{theme.amber}" stroke="{theme.orange}" stroke-width="1"/>
</svg>
"""
    ET.fromstring(svg)
    return svg


def build_all_svgs(out_dir: Path, waka: WakaMetrics, gh: GitHubMetrics) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    outputs = {
        "hero-dark.svg": render_hero_svg(gh, DARK_THEME),
        "hero-light.svg": render_hero_svg(gh, LIGHT_THEME),
        "telemetry-dark.svg": render_telemetry_svg(waka, gh, DARK_THEME),
        "telemetry-light.svg": render_telemetry_svg(waka, gh, LIGHT_THEME),
    }
    written: dict[str, Path] = {}
    for filename, content in outputs.items():
        path = out_dir / filename
        path.write_text(content, encoding="utf-8")
        written[filename] = path
    return written


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build GitHub profile dynamic SVGs.")
    parser.add_argument("--github-user", default="BiboyQG", help="GitHub username to query.")
    parser.add_argument("--out-dir", type=Path, default=Path("dist"), help="Output directory for SVGs.")
    parser.add_argument(
        "--waka-snapshot",
        type=Path,
        default=None,
        help="Explicit local WakaTime JSON fixture path for offline tests/previews.",
    )
    parser.add_argument(
        "--github-snapshot",
        type=Path,
        default=None,
        help="Explicit local GitHub GraphQL JSON fixture path for offline tests/previews.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    synced_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    if args.waka_snapshot is not None:
        waka_payload = json.loads(args.waka_snapshot.read_text(encoding="utf-8"))
        waka = parse_waka_payload(waka_payload)
    else:
        waka_token = os.environ.get("WAKATIME_API_KEY", "")
        waka = fetch_waka_metrics(waka_token)

    if args.github_snapshot is not None:
        gh_pages = json.loads(args.github_snapshot.read_text(encoding="utf-8"))
        pages = gh_pages if isinstance(gh_pages, list) else [gh_pages]
        gh = parse_github_pages(pages, synced_date=synced_date)
    else:
        gh_token = os.environ.get("GITHUB_TOKEN", "")
        gh = fetch_github_metrics(args.github_user, gh_token, synced_date=synced_date)

    written = build_all_svgs(args.out_dir, waka=waka, gh=gh)
    for name, path in written.items():
        print(f"wrote {name} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
