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
        "login": "BiboyQG",
        "repositories": {
            "totalCount": total_count,
            "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
            "nodes": repos,
        },
    }
    if include_calendar:
        weeks = []
        for w in range(53):
            days = []
            for d in range(7):
                month = ((w // 4) % 12) + 1
                day_num = ((w * 7 + d) % 28) + 1
                days.append({
                    "contributionCount": (w + d) % 9,
                    "date": f"2026-{month:02d}-{day_num:02d}",
                    "weekday": d,
                })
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
        waka = bp.parse_waka_payload(self.seed_payload)
        page = _sample_github_page(
            repos=[
                {"name": "WeChat-MCP", "stargazerCount": 313},
                {"name": "repo<script>&test", "stargazerCount": 42},
            ]
        )
        gh = bp.parse_github_pages([page], synced_date="2026-12-12")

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
                self.assertIn("prefers-reduced-motion", raw)

    def test_github_query_strictly_requests_public_non_fork_repos(self) -> None:
        self.assertIn("privacy: PUBLIC", bp.GITHUB_QUERY)
        self.assertIn("isFork: false", bp.GITHUB_QUERY)
        cc_section = bp.GITHUB_QUERY.split("contributionsCollection", 1)[1]
        self.assertNotIn("repositories", cc_section)


if __name__ == "__main__":
    unittest.main()
