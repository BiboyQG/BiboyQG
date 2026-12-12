#!/usr/bin/env python3
"""Generate dark/light SVG figures for Banghao Chi's GitHub profile."""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import html
import itertools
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
    public_repos: int
    total_stars: int
    yearly_contributions: int
    yearly_commits: int
    yearly_prs: int
    wechat_mcp_stars: int
    weeks: tuple[tuple[ContributionDay, ...], ...]
    synced_date: str


@dataclass(frozen=True)
class ThemePalette:
    page: str
    ink: str
    ink_soft: str
    ink_faint: str
    rule: str
    accent: str
    blocks: tuple[str, str, str, str, str]


# Each figure is painted on the page color of GitHub's default theme, so it looks
# frameless there and stays readable where the page behind it is another color
# (a different GitHub theme, or a viewer that picks the other variant). The inks
# are the page's own text colors. The accent is the only hue: `chi`, the ball
# and the walk (route, walker, today's ring).
DARK_THEME = ThemePalette(
    page="#0d1117",
    ink="#e6edf3",
    ink_soft="#9198a1",
    ink_faint="#7d8590",
    rule="#30363d",
    accent="#f0883e",
    blocks=("#161b22", "#272e38", "#3f4853", "#66707c", "#a4adb8"),
)

LIGHT_THEME = ThemePalette(
    page="#ffffff",
    ink="#1f2328",
    ink_soft="#59636e",
    ink_faint="#6e7781",
    rule="#d1d9e0",
    accent="#cf4a0b",
    blocks=("#eff1f4", "#dce1e6", "#bcc4cc", "#8f98a3", "#4d555e"),
)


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
    repositories(
      first: 100
      after: $cursor
      ownerAffiliations: OWNER
      isFork: false
      privacy: PUBLIC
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
        public_repos=public_repos,
        total_stars=total_stars,
        yearly_contributions=yearly_contributions,
        yearly_commits=yearly_commits,
        yearly_prs=yearly_prs,
        wechat_mcp_stars=wechat_stars,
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


# System font stacks only: an SVG loaded through <img> cannot fetch web fonts.
FONT_CSS = """\
.sans { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Noto Sans', Helvetica, Arial, sans-serif; }
    .mono { font-family: ui-monospace, SFMono-Regular, 'SF Mono', Menlo, Consolas, 'Liberation Mono', monospace; }"""


def render_hero_svg(gh: GitHubMetrics, theme: ThemePalette) -> str:
    row = 26
    code_ys = [54 + row * i for i in range(5)]
    stars_comment = (
        f' <tspan fill="{theme.ink_faint}">// {gh.wechat_mcp_stars:,} stars</tspan>'
        if gh.wechat_mcp_stars > 0
        else ""
    )
    code_lines = (
        f'r := <tspan fill="{theme.accent}" font-weight="600">chi</tspan>.NewRouter() '
        f'<tspan fill="{theme.ink_faint}">// also my surname; no relation</tspan>',
        'r.Mount("/sys", Serve("vLLM", "SGLang", "CUDA"))',
        'r.Mount("/rl", Train("verl", "Spreadsheet-RL"))',
        f'r.Post("/mcp", WeChatMCP()){stars_comment}',
        'r.With(StreetWalk("Urbana")).Get("/afk", PingPong)',
    )
    code = "\n    ".join(f'<text x="0" y="{y}">{line}</text>' for y, line in zip(code_ys, code_lines))

    # The rally is a time-space diagram: one lifeline per player and one message
    # per line of code, so every turn sits on the baseline grid of the listing.
    policy_x, tools_x = 603, 857
    reach = 8  # paddle half-width + ball radius + 1px of air
    turn_xs = (policy_x + reach, tools_x - reach)
    turns = [(turn_xs[i % 2], y - 4.5) for i, y in enumerate(code_ys)]
    trace = " ".join(f"{x},{y}" for x, y in turns)
    # The ball is drawn mid-flight on the first leg so that a still frame (reduced
    # motion, rasterizers) shows a rally in progress. Keyframes are offsets from there.
    ball_x = (turns[0][0] + turns[1][0]) / 2
    ball_y = (turns[0][1] + turns[1][1]) / 2
    rally_stops = " ".join(
        f"{25 * i}% {{ transform: translate({x - ball_x}px, {y - ball_y}px); }}"
        for i, (x, y) in enumerate(turns)
    )

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="892" height="184" viewBox="-16 -6 892 184" role="img" aria-label="Go snippet: r := chi.NewRouter() with routes /sys, /rl, /mcp and /afk, beside a rally between a policy and its tools drawn as a sequence diagram">
  <style>
    {FONT_CSS}
    @keyframes rally {{ {rally_stops} }}
    @keyframes policy {{ 0% {{ transform: translateY(0px); }} 50% {{ transform: translateY({2 * row}px); }} 100% {{ transform: translateY({4 * row}px); }} }}
    @keyframes tools {{ 0%, 25% {{ transform: translateY(0px); }} 75%, 100% {{ transform: translateY({2 * row}px); }} }}
    .ball {{ animation: rally 6s linear infinite alternate; }}
    .policy {{ animation: policy 6s ease-in-out infinite alternate; }}
    .tools {{ animation: tools 6s ease-in-out infinite alternate; }}
    @media (prefers-reduced-motion: reduce) {{
      .ball, .policy, .tools {{ animation: none; }}
    }}
  </style>
  <rect class="page" x="-16" y="-6" width="892" height="184" rx="10" fill="{theme.page}"/>

  <g class="mono" font-size="14" fill="{theme.ink}">
    <text x="0" y="20" fill="{theme.ink_faint}">import "github.com/go-chi/chi/v5"</text>
    {code}
  </g>

  <g class="mono" font-size="12" fill="{theme.ink_soft}">
    <text x="{policy_x - 2.5}" y="20">policy</text>
    <text x="{tools_x + 2.5}" y="20" text-anchor="end">tools</text>
  </g>
  <g stroke="{theme.rule}" stroke-width="1">
    <line x1="{policy_x}" y1="32" x2="{policy_x}" y2="166"/>
    <line x1="{tools_x}" y1="32" x2="{tools_x}" y2="166"/>
  </g>
  <polyline points="{trace}" fill="none" stroke="{theme.ink_faint}" stroke-width="1" stroke-linejoin="round" opacity="0.7"/>
  <g class="mono" font-size="10" fill="{theme.ink_faint}">
    <text x="{tools_x - 20}" y="{turns[0][1] + 10.5}" text-anchor="end">tool_call</text>
    <text x="{policy_x + 20}" y="{turns[1][1] + 9.5}">observation</text>
  </g>
  <rect class="policy" x="{policy_x - 2.5}" y="{turns[0][1] - 11}" width="5" height="22" rx="2.5" fill="{theme.ink}"/>
  <rect class="tools" x="{tools_x - 2.5}" y="{turns[1][1] - 11}" width="5" height="22" rx="2.5" fill="{theme.ink}"/>
  <circle class="ball" cx="{ball_x}" cy="{ball_y}" r="4.5" fill="{theme.accent}"/>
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


def _street_corners(weeks: tuple[tuple[ContributionDay, ...], ...]) -> list[tuple[int, int]]:
    """Street corners the walk visits: each month's busiest day, then the latest day.

    A corner (col, row) is the top-left corner of the block at week `col`, weekday
    `row`. Both start at 1, so a block in the first week or on a Sunday is passed
    on its other side and the walk never leaves the streets between blocks.

    When two stops share a column the later one replaces the earlier, so every
    leg moves right and the walk never doubles back along an avenue.
    """
    days = [(col, day) for col, week in enumerate(weeks) for day in week]
    stops = [
        max(month, key=lambda item: item[1].count)
        for _, month in itertools.groupby(days, key=lambda item: item[1].date[:7])
    ]
    stops.append(days[-1])
    return list({max(1, col): max(1, day.weekday) for col, day in stops}.items())


def render_telemetry_svg(waka: WakaMetrics, gh: GitHubMetrics, theme: ThemePalette) -> str:
    width = 860

    # 1. Coding time by language: one series, one ink.
    longest = max(lang.seconds for lang in waka.languages)
    lang_rows: list[str] = []
    for idx, lang in enumerate(waka.languages):
        y = 44 + 21 * idx
        bar_w = max(4.0, 220.0 * lang.seconds / longest)
        name = lang.name if len(lang.name) <= 13 else lang.name[:10] + "..."
        lang_rows.append(
            f'<text x="0" y="{y}" font-size="12.5" fill="{theme.ink}">{html.escape(name)}</text>'
            f'<path d="M112 {y - 9}h{bar_w - 2:.1f}a2 2 0 0 1 2 2v2a2 2 0 0 1 -2 2h-{bar_w - 2:.1f}z" fill="{theme.ink_soft}"/>'
            f'<text x="428" y="{y}" text-anchor="end" font-size="12" fill="{theme.ink}">{lang.compact_time}</text>'
            f'<text x="500" y="{y}" text-anchor="end" font-size="12" fill="{theme.ink_faint}">{lang.share_pct:.1f}%</text>'
        )

    # 2. GitHub totals as plain numbers.
    stats = (
        (f"{gh.total_stars:,}", "stars"),
        (f"{gh.public_repos:,}", "public repos, no forks"),
        (f"{gh.yearly_commits:,}", "commits, past year"),
        (f"{gh.yearly_prs:,}", "PRs, past year"),
    )
    stat_cells = "".join(
        f'<text x="{580 + 140 * (i % 2)}" y="{62 + 62 * (i // 2)}" font-size="26" font-weight="600" fill="{theme.ink}">{value}</text>'
        f'<text x="{580 + 140 * (i % 2)}" y="{80 + 62 * (i // 2)}" font-size="11" fill="{theme.ink_faint}">{label}</text>'
        for i, (value, label) in enumerate(stats)
    )

    # 3. A year of contributions as city blocks, with a walk along the streets between them.
    thresholds = _compute_city_thresholds([d.count for wk in gh.weeks for d in wk])
    pitch_x, pitch_y, gap = 16.3, 12, 4
    block_w, block_h = pitch_x - gap, pitch_y - gap
    grid_y = 226

    blocks: list[str] = []
    month_labels: list[str] = []
    prev_month = ""
    last_label_col = -99
    for col, wk in enumerate(gh.weeks):
        x = col * pitch_x
        month = wk[0].date[5:7]
        if month != prev_month:
            prev_month = month
            # A month that starts within 3 weeks of the last label, or too close
            # to the right edge to fit its name, goes unlabeled.
            if col - last_label_col >= 3 and x + 20 <= width:
                month_labels.append(f'<text x="{x:.1f}" y="218">{MONTH_NAMES[int(month) - 1]}</text>')
                last_label_col = col
        for day in wk:
            fill = theme.blocks[_city_level(day.count, thresholds)]
            blocks.append(
                f'<rect x="{x:.1f}" y="{grid_y + day.weekday * pitch_y}" width="{block_w:.1f}" height="{block_h}" rx="2" fill="{fill}"/>'
            )

    corners = [(col * pitch_x - gap / 2, grid_y + row * pitch_y - gap / 2) for col, row in _street_corners(gh.weeks)]
    route = [(0.0, corners[0][1])]
    for x, y in corners:
        # Along the current street to the next corner's avenue, then down or up it.
        for point in ((x, route[-1][1]), (x, y)):
            if point != route[-1]:
                route.append(point)
    route_points = " ".join(f"{x:.1f},{y:.1f}" for x, y in route)
    today_x, today_y = route[-1]

    # The walker is drawn at today's corner (the still frame) and the keyframes
    # carry it there from the start of the route at a constant pace.
    leg_lengths = [math.dist(a, b) for a, b in zip(route, route[1:])]
    route_length = sum(leg_lengths)
    walk_from, walk_to = 2.0, 90.0  # share of the loop spent walking: fade in before, rest at today and fade out after
    walk_stops = [f"0% {{ transform: translate({-today_x:.1f}px, {route[0][1] - today_y:.1f}px); opacity: 0; }}"]
    walked = 0.0
    for (x, y), leg in zip(route, [0.0] + leg_lengths):
        walked += leg
        pct = walk_from + (walk_to - walk_from) * walked / route_length
        fade_in = " opacity: 1;" if leg == 0.0 else ""
        walk_stops.append(f"{pct:.2f}% {{ transform: translate({x - today_x:.1f}px, {y - today_y:.1f}px);{fade_in} }}")
    walk_stops += ["96% { opacity: 1; }", "100% { opacity: 0; }"]
    walk_seconds = route_length / 36 / ((walk_to - walk_from) / 100)

    legend = "".join(
        f'<rect x="{754 + i * 15}" y="182" width="12" height="8" rx="2" fill="{fill}"/>'
        for i, fill in enumerate(theme.blocks)
    )

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="892" height="354" viewBox="-16 -12 892 354" role="img" aria-label="Coding time by language, GitHub totals, and a year of contributions drawn as city blocks with a walking route between them">
  <style>
    {FONT_CSS}
    @keyframes walk {{ {" ".join(walk_stops)} }}
    .walker {{ animation: walk {walk_seconds:.0f}s linear infinite; }}
    @media (prefers-reduced-motion: reduce) {{
      .walker {{ animation: none; }}
    }}
  </style>
  <rect class="page" x="-16" y="-12" width="892" height="354" rx="10" fill="{theme.page}"/>

  <g class="sans" font-size="10.5" letter-spacing="0.8" fill="{theme.ink_soft}">
    <text x="0" y="12">CODING TIME</text>
    <text x="580" y="12">GITHUB</text>
    <text x="0" y="190">A YEAR ON FOOT</text>
  </g>
  <g class="sans" font-size="10.5" fill="{theme.ink_faint}">
    <text x="500" y="12" text-anchor="end">WakaTime, all time: {waka.filtered_total_compact} of code and markup</text>
    <text x="748" y="190" text-anchor="end">less</text>
    <text x="{width}" y="190" text-anchor="end">more</text>
  </g>
  {legend}
  <g stroke="{theme.rule}" stroke-width="1">
    <line x1="0" y1="22.5" x2="500" y2="22.5"/>
    <line x1="580" y1="22.5" x2="{width}" y2="22.5"/>
    <line x1="0" y1="200.5" x2="{width}" y2="200.5"/>
  </g>

  <g class="mono">{"".join(lang_rows)}</g>
  <g class="sans">{stat_cells}</g>

  <g class="mono" font-size="10" fill="{theme.ink_faint}">{"".join(month_labels)}</g>
  {"".join(blocks)}
  <polyline points="{route_points}" fill="none" stroke="{theme.accent}" stroke-width="1.25" stroke-linejoin="round" stroke-linecap="round"/>
  <circle cx="{today_x:.1f}" cy="{today_y:.1f}" r="5.5" fill="none" stroke="{theme.accent}" stroke-width="1"/>
  <circle class="walker" cx="{today_x:.1f}" cy="{today_y:.1f}" r="2.75" fill="{theme.accent}"/>

  <text x="0" y="326" class="sans" font-size="11" fill="{theme.ink_faint}">{gh.yearly_contributions:,} contributions in the past year. The route keeps to the streets, from one month's busiest day to another, and ends today.</text>
  <text x="{width}" y="326" text-anchor="end" class="mono" font-size="10" fill="{theme.ink_faint}">updated {gh.synced_date}</text>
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
