"""Offline fixtures only; no synthetic activity is written to profile assets."""
import base64
import io
import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import generate_protected_contribution_graph as graph

NS = {"s": "http://www.w3.org/2000/svg"}
TODAY = date(2026, 12, 12)


def fixture(today=TODAY):
    return [graph.Day(today - timedelta(days=364-i), i % 11, i % 13 == 0) for i in range(365)]


def record(**changes):
    entry = {"date": "2026-12-12", "timestamp": "2026-12-12T21:17:00+00:00",
             "observed_contributions": 0, "type": "automated_fallback", "automated": True}
    entry.update(changes)
    return json.dumps(entry)


class ClassificationTests(unittest.TestCase):
    def test_states(self):
        for total, fallback, organic, state in [(0, False, 0, "empty"), (1, False, 1, "low"),
                (1, True, 0, "frozen"), (5, True, 4, "medium"), (20, False, 20, "peak"),
                (0, True, 0, "pending"), (5, False, 5, "high")]:
            with self.subTest(total=total, fallback=fallback):
                day = graph.Day(TODAY, total, fallback)
                self.assertEqual((day.organic, day.state), (organic, state))

    def test_duplicate_ledger(self):
        self.assertEqual(graph.parse_ledger(record() + "\n" + record()), {TODAY})
        self.assertEqual(graph.merge_calendar({TODAY: 5}, {TODAY, TODAY})[0].organic, 4)

    def test_invalid_ledger(self):
        for raw in ['[]', '{}', 'invalid', record(date="2026-02-30"), record(automated=1),
                    record(observed_contributions=True), record(timestamp="2026-12-12"),
                    record(automated=False), record(date="20261212")]:
            with self.subTest(raw=raw), self.assertRaises(RuntimeError):
                graph.parse_ledger(raw)

    def test_other_valid_record_ignored(self):
        self.assertEqual(graph.parse_ledger(record(type="observation", automated=False)), set())

    def test_grace_and_metrics(self):
        days = [graph.Day(TODAY-timedelta(days=2), 2), graph.Day(TODAY-timedelta(days=1), 1, True), graph.Day(TODAY, 0, True)]
        self.assertEqual(graph.metrics(days, TODAY), {"protected_streak": 2, "organic_streak": 0, "freeze_days": 1, "organic_ratio": 50})
        days[1] = graph.Day(TODAY-timedelta(days=1), 3)
        self.assertEqual(graph.current_streak(days, TODAY, True), 2)

    def test_gap_and_empty(self):
        self.assertEqual(graph.current_streak([graph.Day(TODAY-timedelta(days=3), 5)], TODAY), 0)
        self.assertEqual(graph.metrics([], TODAY)["organic_ratio"], 0)
        self.assertEqual(graph.metrics([graph.Day(TODAY, 0)], TODAY)["protected_streak"], 0)


class ApiTests(unittest.TestCase):
    @patch.object(graph, "request_json")
    def test_missing_ledger(self, request):
        for responses in [[{}, []], [{}, [{"name": "data", "type": "dir"}], []]]:
            request.side_effect = responses
            self.assertEqual(graph.fetch_fallback_dates("ledger-token"), set())
            self.assertEqual(request.call_args.args[1], "ledger-token")

    @patch.object(graph, "request_json")
    def test_unauthorized_repository_or_contents(self, request):
        for responses in [[RuntimeError("HTTP 404")], [{}, RuntimeError("HTTP 403")],
                          [{}, [{"name": "data", "type": "dir"}], RuntimeError("HTTP 404")]]:
            request.side_effect = responses
            with self.assertRaises(RuntimeError):
                graph.fetch_fallback_dates("ledger-token")

    @patch.object(graph, "request_json")
    def test_ledger_read(self, request):
        request.side_effect = [{}, [{"name": "data", "type": "dir"}], [{"name": "activity.jsonl", "type": "file"}],
            {"encoding": "base64", "content": base64.b64encode((record()+"\n"+record()).encode()).decode()}]
        self.assertEqual(graph.fetch_fallback_dates("ledger-token"), {TODAY})

    @patch.object(graph, "request_json")
    def test_calendar_validation(self, request):
        items = [{"date": str(day.date), "contributionCount": day.total} for day in fixture()]
        response = {"data": {"viewer": {"login": graph.OWNER}, "user": {"contributionsCollection": {
            "contributionCalendar": {"weeks": [{"contributionDays": items}]}}}}}
        request.return_value = response
        now = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
        self.assertEqual(len(graph.fetch_contributions("contribution-token", now)), 365)
        items.pop()
        with self.assertRaisesRegex(RuntimeError, "Incomplete"):
            graph.fetch_contributions("contribution-token", now)
        items[0]["contributionCount"] = True
        with self.assertRaises(RuntimeError):
            graph.fetch_contributions("contribution-token", now)
        request.return_value = {"errors": [{"message": "private details"}]}
        with self.assertRaisesRegex(RuntimeError, "GraphQL"):
            graph.fetch_contributions("contribution-token", now)

    @patch.object(graph.time, "sleep")
    @patch.object(graph, "urlopen")
    def test_request_failure_and_retries(self, open_url, sleep):
        for code, attempts in [(401, 1), (403, 1), (404, 1), (429, 3), (503, 3)]:
            open_url.reset_mock()
            open_url.side_effect = HTTPError("https://api.github.com", code, "private", {}, None)
            with self.assertRaisesRegex(RuntimeError, str(code)):
                graph.request_json(graph.GRAPHQL_URL, "secret-marker")
            self.assertEqual(open_url.call_count, attempts)
        open_url.side_effect = URLError("private")
        with self.assertRaisesRegex(RuntimeError, "connection failed"):
            graph.request_json(graph.GRAPHQL_URL, "secret-marker")
        with self.assertRaisesRegex(RuntimeError, "token missing"):
            graph.request_json(graph.GRAPHQL_URL, None)

    @patch.object(graph, "urlopen")
    def test_request_success(self, open_url):
        open_url.return_value.__enter__.return_value = io.BytesIO(b'{"ok": true}')
        self.assertEqual(graph.request_json(graph.GRAPHQL_URL, "secret-marker", {"query": "test"}), {"ok": True})
        self.assertEqual(open_url.call_args.args[0].get_method(), "POST")

    def test_api_failures_preserve_assets(self):
        with tempfile.TemporaryDirectory() as directory:
            assets = Path(directory)
            graph.write_outputs({theme: "last valid" for theme in graph.THEMES}, assets)
            for failed_function in ["fetch_contributions", "fetch_fallback_dates"]:
                with patch.object(graph, "fetch_contributions", return_value={TODAY: 1}), \
                     patch.object(graph, "fetch_fallback_dates", return_value=set()), \
                     patch.object(graph, failed_function, side_effect=RuntimeError("failure")), \
                     patch.object(graph, "write_outputs") as writer:
                    with self.assertRaises(RuntimeError):
                        graph.main()
                    writer.assert_not_called()
                self.assertTrue(all(path.read_text() == "last valid" for path in assets.iterdir()))


class SvgTests(unittest.TestCase):
    def test_alignment(self):
        sunday = date(2026, 12, 6)
        self.assertEqual(graph.calendar_position(sunday, sunday), (0, 0))
        self.assertEqual(graph.calendar_position(sunday+timedelta(days=6), sunday), (0, 6))
        self.assertEqual(graph.calendar_position(sunday+timedelta(days=7), sunday), (1, 0))

    def test_geometry_all_alignments_and_boundaries(self):
        # Includes leap day, year/month rollovers, all start weekdays and partial weeks.
        for today in [date(2024, 2, 29), date(2025, 1, 1)] + [TODAY+timedelta(days=i) for i in range(7)]:
            for theme in graph.THEMES:
                days = fixture(today)
                svg = graph.render_svg(days, theme, today)
                root = ET.fromstring(svg)
                cells = root.findall('s:g[@class="cell"]/s:rect', NS)
                self.assertEqual(len(cells), 365)
                for day, rect in zip(days, cells):
                    x, y = float(rect.get("x")), float(rect.get("y"))
                    self.assertGreaterEqual(x, 0)
                    self.assertLessEqual(x + float(rect.get("width")), 780)
                    self.assertLessEqual(y + float(rect.get("height")), 149)
                    self.assertEqual(int(round((y-57)/13.5)), (day.date.weekday()+1) % 7)
                self.assertEqual(svg, graph.render_svg(days, theme, today))
                self.assertIn("prefers-reduced-motion:reduce", svg)
                self.assertIn(".cell{animation:none;opacity:1}", svg)
                self.assertEqual(svg.count('class="freeze-pulse"'), sum(day.state == "frozen" for day in days))
                for forbidden in ["secret-marker", "ledger-token", "activity.jsonl", "timestamp", "streak-keeper", "<script", "href="]:
                    self.assertNotIn(forbidden, svg)
                self.assertIn(theme and graph.THEMES[theme]["peak"], svg)

    def test_window_limit(self):
        days = [graph.Day(day.date, 1) for day in fixture()]
        self.assertIn("365+", graph.render_svg(days, "dark", TODAY))

    def test_placeholders(self):
        for theme in graph.THEMES:
            root = ET.fromstring(graph.render_placeholder(theme))
            self.assertIn("Awaiting first data refresh", "".join(root.itertext()))
            self.assertFalse(root.findall('s:g[@class="cell"]', NS))


    def test_shared_activity_cards(self):
        days = [graph.Day(TODAY-timedelta(days=364-i), 0) for i in range(365)]
        days[-3:] = [graph.Day(TODAY-timedelta(days=2), 3),
                     graph.Day(TODAY-timedelta(days=1), 1, True),
                     graph.Day(TODAY, 2)]
        for theme in graph.THEMES:
            summary = graph.render_activity_card(days, theme, TODAY, "summary")
            root = ET.fromstring(summary)
            values = [item.text for item in root.findall("s:g/s:text", NS)]
            self.assertEqual(values, ["6", "365-day contributions", "3", "Protected streak", "3", "Longest streak (365d)"])
            daily = graph.render_activity_card(days, theme, TODAY, "daily")
            root = ET.fromstring(daily)
            points = root.findall("s:circle", NS)
            self.assertEqual(len(points), 31)
            self.assertEqual(points[-2].get("fill"), graph.THEMES[theme]["frozen"])
            self.assertIn("frozen", points[-2].find("s:title", NS).text)
            self.assertEqual(daily, graph.render_activity_card(days, theme, TODAY, "daily"))
            for svg in (summary, daily):
                for secret in ("activity.jsonl", "ledger-token", "streak-keeper", "<script"):
                    self.assertNotIn(secret, svg)


if __name__ == "__main__":
    unittest.main()
