import copy
from datetime import date, timedelta
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import urllib.error
import xml.etree.ElementTree as ET

from scripts import build_profile as bp


def _sample_github_page(
    has_next: bool = False,
    cursor: str | None = None,
    repos: list[dict] | None = None,
    total_count: int = 3,
    include_calendar: bool = True,
) -> dict:
    if repos is None:
        repos = [
            {"name": "WeChat-MCP", "stargazerCount": 313},
            {"name": "bob-cosyvoice", "stargazerCount": 39},
            {"name": "dotfiles", "stargazerCount": 18},
        ]
    user_obj: dict = {
        "repositories": {
            "totalCount": total_count,
            "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
            "nodes": repos,
        },
    }
    if include_calendar:
        # Shaped like a real calendar: 53 Sunday-first weeks of real dates, ending
        # on a Thursday so that the last week is partial.
        first_sunday = date(2025, 12, 7)
        last_day = date(2026, 12, 10)
        weeks = []
        for w in range(53):
            days = []
            for d in range(7):
                day = first_sunday + timedelta(days=w * 7 + d)
                if day <= last_day:
                    days.append({"contributionCount": (w + d) % 9, "date": day.isoformat(), "weekday": d})
            weeks.append({"contributionDays": days})
        user_obj["contributionsCollection"] = {
            "totalCommitContributions": 505,
            "totalPullRequestContributions": 32,
            "contributionCalendar": {
                "totalContributions": 1679,
                "weeks": weeks,
            },
        }
    return {"data": {"user": user_obj}}


class BuildProfileTests(unittest.TestCase):
    def setUp(self) -> None:
        seed_path = Path(__file__).resolve().parent.parent / "scripts" / "waka_seed.json"
        self.seed_payload = json.loads(seed_path.read_text(encoding="utf-8"))

    def test_parse_waka_filters_noise_and_renormalizes(self) -> None:
        metrics = bp.parse_waka_payload(self.seed_payload)
        names = [lang.name for lang in metrics.languages]
        self.assertEqual(names, ["Python", "Markdown", "TeX", "Bash", "C++", "Lua"])
        for ignored in ("Other", "Text", "JSON", "YAML"):
            self.assertNotIn(ignored, names)
        total_pct = sum(lang.share_pct for lang in metrics.languages)
        self.assertAlmostEqual(total_pct, 100.0, places=4)
        self.assertEqual(metrics.languages[0].compact_time, "301h 53m")
        self.assertEqual(metrics.filtered_total_compact, "565h 07m")

    def test_parse_waka_rejects_empty_or_invalid_payload(self) -> None:
        with self.assertRaises(ValueError):
            bp.parse_waka_payload({})
        with self.assertRaises(ValueError):
            bp.parse_waka_payload({"data": {"languages": [{"name": "Other", "total_seconds": 100}]}})
        with self.assertRaises(ValueError):
            bp.parse_waka_payload({"data": {"languages": [{"name": "Python", "total_seconds": -5}]}})

    def test_fetch_waka_retries_202_even_with_empty_body(self) -> None:
        resp_202 = mock.MagicMock()
        resp_202.status = 202
        resp_202.read.return_value = b""
        resp_202.__enter__.return_value = resp_202

        resp_200 = mock.MagicMock()
        resp_200.status = 200
        resp_200.read.return_value = json.dumps(self.seed_payload).encode("utf-8")
        resp_200.__enter__.return_value = resp_200

        with mock.patch("urllib.request.urlopen", side_effect=[resp_202, resp_200]) as mocked_open:
            with mock.patch("time.sleep"):
                metrics = bp.fetch_waka_metrics("waka_oauth_sample", retry_delay_seconds=0.01)
        self.assertEqual(mocked_open.call_count, 2)
        self.assertEqual(metrics.languages[0].name, "Python")

    def test_fetch_waka_fails_fast_on_403(self) -> None:
        err = urllib.error.HTTPError(
            url=bp.WAKATIME_STATS_URL,
            code=403,
            msg="Forbidden",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(b'{"error":"API Keys are only for plugins"}'),
        )
        with mock.patch("urllib.request.urlopen", side_effect=err) as mocked_open:
            with self.assertRaises(RuntimeError) as ctx:
                bp.fetch_waka_metrics("waka_plugin_key", retry_delay_seconds=0.01)
        self.assertEqual(mocked_open.call_count, 1)
        self.assertIn("HTTP 403", str(ctx.exception))

    def test_parse_github_pages_merges_paginated_repositories(self) -> None:
        p1 = _sample_github_page(
            has_next=True,
            cursor="cur1",
            repos=[{"name": "WeChat-MCP", "stargazerCount": 313}],
            total_count=2,
            include_calendar=True,
        )
        p2 = _sample_github_page(
            has_next=False,
            cursor=None,
            repos=[{"name": "dotfiles & <tools>", "stargazerCount": 25}],
            total_count=2,
            include_calendar=False,
        )
        gh = bp.parse_github_pages([p1, p2], synced_date="2026-12-12")
        self.assertEqual(gh.total_stars, 338)
        self.assertEqual(gh.wechat_mcp_stars, 313)
        self.assertEqual(len(gh.weeks), 53)

    def test_render_svgs_produce_strict_xml_without_unsafe_elements(self) -> None:
        # The language name is the one external string drawn into an SVG.
        payload = copy.deepcopy(self.seed_payload)
        payload["data"]["languages"].append({"name": "F<script>&", "total_seconds": 2000000.0})
        waka = bp.parse_waka_payload(payload)
        gh = bp.parse_github_pages([_sample_github_page()], synced_date="2026-12-12")

        with tempfile.TemporaryDirectory() as tmp:
            written = bp.build_all_svgs(Path(tmp), waka=waka, gh=gh)
            self.assertEqual(
                set(written.keys()),
                {"hero-dark.svg", "hero-light.svg", "telemetry-dark.svg", "telemetry-light.svg"},
            )
            for name, path in written.items():
                raw = path.read_text(encoding="utf-8")
                root = ET.fromstring(raw)
                self.assertTrue(root.tag.endswith("svg"), msg=name)
                self.assertNotIn("<script", raw.lower())
                self.assertNotIn("foreignobject", raw.lower())
                self.assertNotIn("@import", raw.lower())
                self.assertNotIn("<a ", raw.lower())
                self.assertIn("prefers-reduced-motion", raw)
                # A symbol missing from the viewer's monospace font is drawn in a
                # fallback font mid-line, so the figures stick to ASCII.
                self.assertTrue(raw.isascii(), msg=name)
            self.assertIn("F&lt;script&gt;&amp;", written["telemetry-dark.svg"].read_text(encoding="utf-8"))

    def test_hero_comment_shows_wechat_mcp_stars_only_when_the_repo_has_some(self) -> None:
        gh = bp.parse_github_pages([_sample_github_page()], synced_date="2026-12-12")
        self.assertIn("// 313 stars", bp.render_hero_svg(gh, bp.DARK_THEME))

        other = _sample_github_page(repos=[{"name": "dotfiles", "stargazerCount": 18}])
        gh_without = bp.parse_github_pages([other], synced_date="2026-12-12")
        self.assertNotIn("stars", bp.render_hero_svg(gh_without, bp.DARK_THEME))

    def test_street_corners_visit_each_months_busiest_day_then_latest_day(self) -> None:
        def week(*days: tuple[str, int, int]) -> tuple[bp.ContributionDay, ...]:
            return tuple(bp.ContributionDay(date=date, count=count, weekday=weekday) for date, count, weekday in days)

        november = (
            week(("2026-11-15", 1, 0), ("2026-11-16", 2, 1)),
            # November's busiest day is a Sunday: the walk passes below it, on row 1.
            week(("2026-11-22", 9, 0), ("2026-11-23", 1, 1)),
            # One week holds the end of November and the start of December.
            week(("2026-11-29", 2, 0), ("2026-11-30", 3, 1), ("2026-12-01", 0, 2), ("2026-12-02", 7, 3)),
        )
        quiet_last_week = week(("2026-12-06", 4, 0), ("2026-12-07", 5, 1), ("2026-12-08", 0, 2))
        self.assertEqual(bp._street_corners((*november, quiet_last_week)), [(1, 1), (2, 3), (3, 2)])

        # December's busiest day now falls in the same week as the latest day:
        # that week gets one stop, the latest day.
        busy_last_week = week(("2026-12-06", 8, 0), ("2026-12-07", 5, 1), ("2026-12-08", 0, 2))
        self.assertEqual(bp._street_corners((*november, busy_last_week)), [(1, 1), (3, 2)])

    def test_walk_route_keeps_to_streets_and_ends_at_the_walker(self) -> None:
        # The walk reaches the last week along the bottom street (November's
        # busiest day is a Saturday) while December's busiest day sits higher up
        # in that same week, above the latest day.
        page = _sample_github_page()
        busiest = {"2026-11-28": 60, "2026-12-07": 50}
        for wk in page["data"]["user"]["contributionsCollection"]["contributionCalendar"]["weeks"]:
            for day in wk["contributionDays"]:
                day["contributionCount"] = busiest.get(day["date"], day["contributionCount"])
        waka = bp.parse_waka_payload(self.seed_payload)
        gh = bp.parse_github_pages([page], synced_date="2026-12-12")
        root = ET.fromstring(bp.render_telemetry_svg(waka, gh, bp.LIGHT_THEME))
        ns = {"svg": "http://www.w3.org/2000/svg"}

        route = [
            tuple(float(v) for v in point.split(","))
            for point in root.find("svg:polyline", ns).get("points").split()
        ]
        blocks = [
            tuple(float(rect.get(name)) for name in ("x", "y", "width", "height"))
            for rect in root.findall("svg:rect", ns)
            if rect.get("class") != "page"
        ]
        self.assertEqual(route[0][0], 0.0)
        legs = list(zip(route, route[1:]))
        for (x0, y0), (x1, y1) in legs:
            self.assertTrue((x0 == x1) != (y0 == y1), msg=f"{(x0, y0)} -> {(x1, y1)} is not one straight street")
            self.assertGreaterEqual(x1, x0)
            # A street is the gap between blocks: the leg stays 1px clear of every block.
            for bx, by, bw, bh in blocks:
                touches_block = (
                    bx - 1 < max(x0, x1) and min(x0, x1) < bx + bw + 1
                    and by - 1 < max(y0, y1) and min(y0, y1) < by + bh + 1
                )
                self.assertFalse(touches_block, msg=f"{(x0, y0)} -> {(x1, y1)} leaves the street")
        # Two vertical legs in a row would mean walking an avenue up and back down.
        for (a, b), (c, d) in zip(legs, legs[1:]):
            self.assertFalse(a[0] == b[0] and c[0] == d[0], msg=f"walk doubles back at {b}")

        walker = root.find("svg:circle[@class='walker']", ns)
        self.assertEqual((float(walker.get("cx")), float(walker.get("cy"))), route[-1])

    def test_github_query_strictly_requests_public_non_fork_repos(self) -> None:
        self.assertIn("privacy: PUBLIC", bp.GITHUB_QUERY)
        self.assertIn("isFork: false", bp.GITHUB_QUERY)
        cc_section = bp.GITHUB_QUERY.split("contributionsCollection", 1)[1]
        self.assertNotIn("repositories", cc_section)


if __name__ == "__main__":
    unittest.main()
