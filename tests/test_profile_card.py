import io
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import update_readme


ROOT = Path(__file__).resolve().parents[1]


class ProfileCardTests(unittest.TestCase):
    def test_graphql_retries_non_json_gateway_errors(self):
        error = urllib.error.HTTPError(
            "https://api.github.com/graphql", 502, "Bad Gateway", {},
            io.BytesIO(b"<html>upstream request timeout</html>"),
        )
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.read.return_value = b'{"data":{"viewer":{"login":"kayahickindev"}}}'
        with (
            mock.patch.object(update_readme.urllib.request, "urlopen",
                              side_effect=[error, response]) as request,
            mock.patch.object(update_readme.time, "sleep"),
        ):
            result = update_readme.graphql("query { viewer { login } }", {},
                                           "secret", "profile")
        self.assertEqual(result["viewer"]["login"], "kayahickindev")
        self.assertEqual(request.call_count, 2)

    def test_graphql_persistent_gateway_errors_fail_after_bounded_retries(self):
        errors = [urllib.error.HTTPError(
            "https://api.github.com/graphql", 502, "Bad Gateway", {},
            io.BytesIO(b"Bad Gateway"),
        ) for _ in range(4)]
        with (
            mock.patch.object(update_readme.urllib.request, "urlopen",
                              side_effect=errors) as request,
            mock.patch.object(update_readme.time, "sleep"),
        ):
            with self.assertRaisesRegex(RuntimeError, "unavailable: HTTP 502"):
                update_readme.graphql("query {}", {}, "secret", "profile")
        self.assertEqual(request.call_count, 4)

    def test_github_server_error_is_returned_for_bounded_retry(self):
        error = urllib.error.HTTPError(
            "https://api.github.com/test",
            500,
            "Internal Server Error",
            {},
            io.BytesIO(b'{"message":"try again"}'),
        )
        with mock.patch.object(update_readme.urllib.request, "urlopen", side_effect=error):
            status, body = update_readme.gh("/graphql", "secret")

        self.assertEqual(status, 500)
        self.assertEqual(body, {"message": "try again"})

    def test_language_gateway_failure_cannot_look_like_an_empty_repository(self):
        error = urllib.error.HTTPError(
            "https://api.github.com/repos/owner/repo/languages", 502,
            "Bad Gateway", {}, io.BytesIO(b"Bad Gateway"),
        )
        with mock.patch.object(update_readme.urllib.request, "urlopen", side_effect=error):
            with self.assertRaisesRegex(RuntimeError, "unavailable: HTTP 502"):
                update_readme.gh("/repos/owner/repo/languages", "secret")

    def test_generated_svgs_have_expected_dynamic_fields(self):
        for name in ("dark_mode.svg", "light_mode.svg"):
            path = ROOT / name
            ET.parse(path)
            svg = path.read_text(encoding="utf-8")
            self.assertIn("Claude Code, Codex, Ghostty, Wispr Flow, Herdr", svg)
            self.assertNotIn("OpenClaw", svg)
            self.assertNotIn("Product data", svg)
            self.assertNotIn("GitHub data", svg)
            self.assertIn('class="addColor" id="loc_add"', svg)
            self.assertIn('class="delColor" id="loc_del"', svg)
            for duplicate in ("Co-founder", "Cleveland", "Email.Work", "Website",
                              "@KayaHickin", "Followers"):
                self.assertNotIn(duplicate, svg)
            # The portrait is part of the card: 412 one-pixel rows of art.
            self.assertIn('class="ascii"', svg)
            art = svg.split('class="ascii">')[1].split("</text>")[0]
            self.assertEqual(art.count("<tspan"), 412, name)
            self.assertGreater(len(re.sub(r"<[^>]+>|\s", "", art)), 20000, name)
            self.assertIn('id="downloads_data"', svg)
            self.assertRegex(svg, r'id="age_data">\d+ years?, \d+ months?, \d+ days?<')
            # Trend line, load animation and cursor, with a reduced-motion opt-out.
            self.assertRegex(svg, r'id="trend_data">\+[\d,]+<')
            self.assertIn('<polyline id="trend_line"', svg)
            self.assertIn('<g class="cover">', svg)
            self.assertIn('class="cursor"', svg)
            self.assertIn("@keyframes reveal", svg)
            self.assertIn("prefers-reduced-motion: reduce", svg)
            self.assertIn('id="paid_data"', svg)
            self.assertIn('id="arr_data"', svg)
            self.assertIn('id="actions_data"', svg)
            self.assertIn('id="rating_data"', svg)
            self.assertIn('id="reviews_data"', svg)
            self.assertIn("Contributions (1y)", svg)
            self.assertIn('id="contribution_data"', svg)
            self.assertNotIn("Xcode", svg)
            self.assertNotIn("Contributed", svg)
            self.assertNotIn('id="contrib_data"', svg)
            self.assertNotIn('id="commit_data"', svg)

    @staticmethod
    def site_snapshot(generated_at="2026-07-14T04:15:41.262Z"):
        return {
            "generatedAt": generated_at,
            "metrics": {
                "appDownloads": {"raw": 30000},
                "appStoreRating": {"raw": 4.72},
                "appStoreReviews": {"raw": 973},
                "futureSelfActions": {"raw": 163363},
                "coachingValueDelivered": {"raw": 10618595},
                "payingSubscribers": {"raw": 2000, "display": "2,000+"},
                "paidSubscribersEver": {
                    "display": "2.7K+",
                    "label": "Active Paid Subscribers",
                },
                "arr": {"display": "$113K+", "label": "Annual Run Rate"},
            },
        }

    def test_personal_site_snapshot_drives_traction_values(self):
        now = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
        with mock.patch.object(
            update_readme, "fetch_json_url", return_value=self.site_snapshot()
        ):
            values, generated_at = update_readme.fetch_site_stats(now=now)

        self.assertEqual(generated_at, "2026-07-14T04:15:41.262Z")
        self.assertEqual(values["downloads_data"], "30,000")
        self.assertEqual(values["paid_data"], "2,000+")
        self.assertEqual(values["arr_data"], "$113K+")
        self.assertEqual(values["actions_data"], "163,363")
        self.assertEqual(values["rating_data"], "4.7")
        self.assertEqual(values["reviews_data"], "973")

    def test_paid_count_requires_the_public_floor_even_if_exact_counts_exist(self):
        snapshot = self.site_snapshot()
        snapshot["metrics"]["paidSubscribers"] = {"raw": 2737}
        now = datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
        with mock.patch.object(update_readme, "fetch_json_url", return_value=snapshot):
            values, _ = update_readme.fetch_site_stats(now=now)
            self.assertEqual(values["paid_data"], "2,000+")
            for display in (None, " ", "2,737", "2,737+", "2.7K+", "2,000+<"):
                with self.subTest(display=display):
                    snapshot["metrics"]["payingSubscribers"]["display"] = display
                    with self.assertRaisesRegex(RuntimeError, "payingSubscribers"):
                        update_readme.fetch_site_stats(now=now)
            del snapshot["metrics"]["payingSubscribers"]
            with self.assertRaisesRegex(RuntimeError, "payingSubscribers"):
                update_readme.fetch_site_stats(now=now)

    def test_daily_refresh_waits_for_new_snapshot(self):
        with (
            mock.patch.dict(update_readme.os.environ, {"REQUIRE_TODAYS_METRICS": "1"}),
            mock.patch.object(update_readme, "fetch_json_url", return_value=self.site_snapshot()),
        ):
            with self.assertRaisesRegex(RuntimeError, "today"):
                update_readme.fetch_site_stats(now=datetime(2026, 7, 15, 6, tzinfo=timezone.utc))

    def test_stale_personal_site_snapshot_is_rejected(self):
        now = datetime(2026, 7, 17, 12, tzinfo=timezone.utc)
        with mock.patch.object(
            update_readme, "fetch_json_url", return_value=self.site_snapshot()
        ):
            with self.assertRaisesRegex(RuntimeError, "not fresh"):
                update_readme.fetch_site_stats(now=now)

    def test_sensitive_profile_metrics_require_public_display_values(self):
        snapshot = self.site_snapshot()
        del snapshot["metrics"]["arr"]["display"]

        with mock.patch.object(
            update_readme, "fetch_json_url", return_value=snapshot
        ):
            with self.assertRaisesRegex(RuntimeError, "invalid profile metric arr"):
                update_readme.fetch_site_stats(
                    now=datetime(2026, 7, 14, 12, tzinfo=timezone.utc)
                )

    def test_portrait_sources_fit_the_left_panel(self):
        for polarity in ("dark", "light"):
            lines = (ROOT / "tools" / f"ascii_art_{polarity}.txt").read_text(
                encoding="utf-8"
            ).splitlines()
            self.assertLessEqual(len(lines), 412, polarity)
            self.assertLessEqual(max(map(len, lines)), 430, polarity)
            # The crop should start on the subject, not well above it. Counted
            # as a fraction of the grid so it survives a density change.
            head = max(1, round(len(lines) * 0.08))
            self.assertTrue(any(lines[:head]), polarity)

    def test_cards_scale_instead_of_clipping(self):
        for name in ("dark_mode.svg", "light_mode.svg"):
            root = ET.parse(ROOT / name).getroot()
            self.assertEqual(root.attrib.get("viewBox"), "0 0 985 545", name)

    def test_language_bar_segments_fill_the_track(self):
        totals = json.loads(
            (ROOT / "language_stats.json").read_text(encoding="utf-8")
        )
        self.assertTrue(totals["languages"])
        for name in ("dark_mode.svg", "light_mode.svg"):
            svg = (ROOT / name).read_text(encoding="utf-8")
            self.assertIn('clip-path="url(#barClip)"', svg)
            group = svg.split('<g clip-path="url(#barClip)">')[1].split("</g>")[0]
            segments = re.findall(
                r'<rect x="([\d.]+)" y="464" width="([\d.]+)"', group
            )
            self.assertGreaterEqual(len(segments), 2, name)
            covered = sum(float(width) for _, width in segments)
            self.assertAlmostEqual(covered, 258.0, delta=0.5, msg=name)
            # Database dumps and exported pages stay out of the bar.
            legend_names = re.findall(r'<text x="[\d.]+" y="\d+">([^<]+) <tspan', svg)
            self.assertTrue(legend_names, name)
            for excluded in ("PLpgSQL", "HTML"):
                self.assertNotIn(excluded, legend_names, name)
            hand_written = [entry["name"] for entry in totals["languages"]
                            if entry["name"] not in ("PLpgSQL", "HTML")]
            self.assertEqual(legend_names[0], hand_written[0], name)

    def test_widest_readout_line_stays_inside_the_card(self):
        """The lines-of-code row is the one that outgrows the panel.

        It used to be clamped to a single leader dot and allowed to run two
        columns long, which pushed the totals off the right edge of the card.
        """
        for name in ("dark_mode.svg", "light_mode.svg"):
            svg = (ROOT / name).read_text(encoding="utf-8")
            rows = re.findall(r'<tspan x="318" y="(\d+)" class="cc">\. </tspan>', svg)
            self.assertTrue(rows)
            for row_y in rows:
                line = svg.split(f'<tspan x="318" y="{row_y}" class="cc">. </tspan>')[1]
                line = line.split('<tspan x="318" y=')[0]
                text = re.sub(r"<[^>]+>", "", line).replace("\n", "")
                text = (text.replace("&amp;", "&").replace("&lt;", "<")
                        .replace("&gt;", ">"))
                self.assertEqual(len(text) + 2, 63, (name, row_y, text))

    def test_rebuild_is_stable_and_preserves_refreshed_values(self):
        """The nightly job runs the builder right after the refresh.

        If a rebuild did not round-trip the values it just wrote, every night
        would reset the card to the fallback snapshot in the builder.
        """
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(
                [sys.executable, str(ROOT / "tools" / "build_svg.py"),
                 "--output-dir", directory],
                check=True, capture_output=True, cwd=ROOT,
            )
            rebuilt = (Path(directory) / "dark_mode.svg").read_text(encoding="utf-8")
        self.assertEqual(rebuilt, (ROOT / "dark_mode.svg").read_text(encoding="utf-8"))

    def test_calendar_total_is_used_without_contributed_repo_count(self):
        graphql_queries = []

        def fake_gh(path, _token, method="GET", body=None):
            if path == "/user":
                return 200, {"followers": 9}
            if path.startswith("/user/repos"):
                return 200, [{"full_name": "kayahickindev/profile", "node_id": "R_profile"}]
            if path.startswith("/search/issues"):
                return 200, {"total_count": 591}
            if path.endswith("/languages"):
                return 200, {"Python": 100}
            if path == "/graphql":
                graphql_queries.append(body["query"])
                if "history(" in body["query"]:
                    return 200, {
                        "data": {
                            "repository": {
                                "defaultBranchRef": {
                                    "target": {
                                        "history": {
                                            "nodes": [
                                                {
                                                    "additions": 20,
                                                    "deletions": 5,
                                                    "parents": {"totalCount": 1},
                                                }
                                            ],
                                            "pageInfo": {
                                                "hasNextPage": False,
                                                "endCursor": None,
                                            },
                                        }
                                    }
                                }
                            }
                        }
                    }
                return 200, {
                    "data": {
                        "user": {
                            "id": "U_1",
                            "contributionsCollection": {
                                "startedAt": "2025-07-06T07:00:00Z",
                                "endedAt": "2026-07-11T06:59:59Z",
                                "contributionCalendar": {
                                    "totalContributions": 4360
                                },
                            }
                        },
                        "viewer": {
                            "repositoriesContributedTo": {"nodes": []}
                        },
                    }
                }
            raise AssertionError(path)

        with tempfile.TemporaryDirectory() as directory:
            language_path = Path(directory) / "language_stats.json"
            with (
                mock.patch.object(update_readme, "gh", side_effect=fake_gh),
                mock.patch.object(
                    update_readme, "fetch_repo_head", return_value="head-1"
                ),
            ):
                values = update_readme.fetch_stats(
                    "secret", language_stats_path=language_path
                )
            language_totals = json.loads(language_path.read_text(encoding="utf-8"))

        self.assertEqual(values["contribution_data"], "4,360")
        self.assertEqual(language_totals["languages"], [{"name": "Python", "bytes": 100}])
        self.assertNotIn("commit_data", values)
        self.assertNotIn("contrib_data", values)
        self.assertEqual(values["loc_data"], "15")
        self.assertIn("contributionsCollection", graphql_queries[0])
        self.assertNotIn("totalCount", graphql_queries[0])

    def test_unavailable_loc_fails_instead_of_publishing_partial_total(self):
        responses = {
            "/user": (200, {"followers": 9}),
            "/user/repos?affiliation=owner&per_page=100&page=1": (
                200,
                [{"full_name": "kayahickindev/profile", "node_id": "R_profile"}],
            ),
        }

        def fake_gh(path, _token, method="GET", body=None):
            if path in responses:
                return responses[path]
            if path.startswith("/search/issues"):
                return 200, {"total_count": 591}
            if path == "/graphql":
                if "history(" in body["query"]:
                    return 200, {"errors": [{"message": "history unavailable"}]}
                return 200, {
                    "data": {
                        "user": {
                            "id": "U_1",
                            "contributionsCollection": {
                                "startedAt": "start",
                                "endedAt": "end",
                                "contributionCalendar": {
                                    "totalContributions": 4360
                                },
                            }
                        },
                        "viewer": {
                            "repositoriesContributedTo": {"nodes": []}
                        },
                    }
                }
            if path.endswith("/languages"):
                return 200, {"Python": 100}
            raise AssertionError(path)

        with (
            mock.patch.object(update_readme, "gh", side_effect=fake_gh),
            mock.patch.object(update_readme, "fetch_repo_head", return_value="head-1"),
        ):
            with self.assertRaisesRegex(RuntimeError, "GraphQL error"):
                update_readme.fetch_stats("secret")

    def test_repository_without_source_languages_is_excluded_from_loc(self):
        def fake_gh(path, _token, method="GET", body=None):
            if path == "/user":
                return 200, {"followers": 9}
            if path.startswith("/user/repos"):
                return 200, [
                    {"full_name": "kayahickindev/profile", "node_id": "R_profile"},
                    {"full_name": "kayahickindev/calendar-fixture", "node_id": "R_calendar-fixture"},
                ]
            if path.startswith("/search/issues"):
                return 200, {"total_count": 591}
            if path == "/graphql":
                if "history(" in body["query"]:
                    return 200, {
                        "data": {
                            "repository": {
                                "defaultBranchRef": {
                                    "target": {
                                        "history": {
                                            "nodes": [
                                                {
                                                    "additions": 20,
                                                    "deletions": 5,
                                                    "parents": {"totalCount": 1},
                                                }
                                            ],
                                            "pageInfo": {
                                                "hasNextPage": False,
                                                "endCursor": None,
                                            },
                                        }
                                    }
                                }
                            }
                        }
                    }
                return 200, {
                    "data": {
                        "user": {
                            "id": "U_1",
                            "contributionsCollection": {
                                "startedAt": "start",
                                "endedAt": "end",
                                "contributionCalendar": {"totalContributions": 4360},
                            }
                        },
                        "viewer": {"repositoriesContributedTo": {"nodes": []}},
                    }
                }
            if path == "/repos/kayahickindev/profile/languages":
                return 200, {"Python": 100}
            if path == "/repos/kayahickindev/calendar-fixture/languages":
                return 200, {}
            raise AssertionError(path)

        with (
            mock.patch.object(update_readme, "gh", side_effect=fake_gh),
            mock.patch.object(update_readme, "fetch_repo_head", return_value="head-1"),
        ):
            values = update_readme.fetch_stats("secret")

        self.assertEqual(values["loc_data"], "15")

    def test_graphql_loc_paginates_and_skips_merge_commits(self):
        def fake_gh(path, _token, method="GET", body=None):
            if path != "/graphql":
                raise AssertionError(path)
            if body["variables"]["cursor"] is None:
                return 200, {
                    "data": {
                        "repository": {
                            "defaultBranchRef": {
                                "target": {
                                    "history": {
                                        "nodes": [
                                            {
                                                "additions": 20,
                                                "deletions": 5,
                                                "parents": {"totalCount": 1},
                                            },
                                            {
                                                "additions": 100,
                                                "deletions": 100,
                                                "parents": {"totalCount": 2},
                                            },
                                        ],
                                        "pageInfo": {
                                            "hasNextPage": True,
                                            "endCursor": "next",
                                        },
                                    }
                                }
                            }
                        }
                    }
                }
            return 200, {
                "data": {
                    "repository": {
                        "defaultBranchRef": {
                            "target": {
                                "history": {
                                    "nodes": [
                                        {
                                            "additions": 8,
                                            "deletions": 3,
                                            "parents": {"totalCount": 1},
                                        }
                                    ],
                                    "pageInfo": {
                                        "hasNextPage": False,
                                        "endCursor": None,
                                    },
                                }
                            }
                        }
                    }
                }
            }

        with mock.patch.object(update_readme, "gh", side_effect=fake_gh):
            additions, deletions = update_readme.fetch_repo_loc(
                "kayahickindev/kayahickindev", "U_1", "secret"
            )

        self.assertEqual(additions, 28)
        self.assertEqual(deletions, 8)

    def test_unchanged_repository_reuses_cached_loc(self):
        cache = {
            "kayahickindev/example": {
                "headOid": "same-head",
                "additions": 120,
                "deletions": 20,
            }
        }
        with (
            mock.patch.object(
                update_readme, "fetch_repo_head", return_value="same-head"
            ),
            mock.patch.object(update_readme, "fetch_repo_loc") as fetch_repo_loc,
        ):
            result = update_readme.fetch_cached_repo_loc(
                "kayahickindev/example", "U_1", "secret", cache
            )

        self.assertEqual(result[:2], (120, 20))
        fetch_repo_loc.assert_not_called()

    def test_history_timeout_reduces_page_size_without_recounting_prior_page(self):
        def page(additions, deletions, cursor):
            return {"repository": {"defaultBranchRef": {"target": {"history": {
                "nodes": [{"additions": additions, "deletions": deletions,
                           "parents": {"totalCount": 1}}],
                "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor},
            }}}}}

        with mock.patch.object(update_readme, "graphql", side_effect=[
            page(20, 5, "next"),
            RuntimeError("GitHub GraphQL history unavailable: HTTP 502"),
            page(8, 3, None),
        ]) as query:
            result = update_readme.fetch_repo_loc("owner/repo", "U_1", "secret")
        self.assertEqual(result, (28, 8))
        variables = [call.args[1] for call in query.call_args_list]
        self.assertEqual([v["pageSize"] for v in variables], [25, 25, 5])
        self.assertEqual([v["cursor"] for v in variables], [None, "next", "next"])

    def test_completed_repository_is_cached_when_later_repository_fails(self):
        summary = {
            "user": {"id": "U_1", "contributionsCollection": {
                "startedAt": "start", "endedAt": "end",
                "contributionCalendar": {"totalContributions": 10},
            }},
            "viewer": {"repositoriesContributedTo": {"nodes": []}},
        }

        def fake_gh(path, _token):
            if path == "/user":
                return 200, {"followers": 9}
            if path.startswith("/user/repos"):
                return 200, [{"full_name": "owner/first", "node_id": "R_first"}, {"full_name": "owner/second", "node_id": "R_second"}]
            if path.startswith("/search/issues"):
                return 200, {"total_count": 10}
            if path.endswith("/languages"):
                return 200, {"Python": 100}
            raise AssertionError(path)

        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "loc.json"
            with (
                mock.patch.object(update_readme, "gh", side_effect=fake_gh),
                mock.patch.object(update_readme, "graphql", return_value=summary),
                mock.patch.object(update_readme, "fetch_repo_head", return_value="head"),
                mock.patch.object(update_readme, "fetch_repo_loc", side_effect=[
                    (120, 20), RuntimeError("history unavailable"),
                ]),
            ):
                with self.assertRaisesRegex(RuntimeError, "history unavailable"):
                    update_readme.fetch_stats("secret", loc_cache_path=cache_path)
            cache = update_readme.load_loc_cache(cache_path)
        self.assertEqual(cache, {"R_first": {
            "headOid": "head", "additions": 120, "deletions": 20,
        }})

    def test_changed_repository_refreshes_cached_loc(self):
        cache = {
            "kayahickindev/example": {
                "headOid": "old-head",
                "additions": 120,
                "deletions": 20,
            }
        }
        # History that no longer contains the cached head cannot be advanced.
        with (
            mock.patch.object(
                update_readme, "fetch_repo_head", return_value="new-head"
            ),
            mock.patch.object(
                update_readme, "advance_repo_loc", return_value=None
            ) as advance,
            mock.patch.object(
                update_readme, "fetch_repo_loc", return_value=(150, 30)
            ) as fetch_repo_loc,
        ):
            result = update_readme.fetch_cached_repo_loc(
                "kayahickindev/example", "U_1", "secret", cache
            )

        self.assertEqual(result[:2], (150, 30))
        self.assertEqual(result[2]["headOid"], "new-head")
        advance.assert_called_once()
        fetch_repo_loc.assert_called_once()

    def test_changed_repository_counts_only_new_commits(self):
        cache = {"owner/repo": {"headOid": "old", "additions": 120, "deletions": 20}}
        with (
            mock.patch.object(update_readme, "fetch_repo_head", return_value="new"),
            mock.patch.object(update_readme, "next_step", return_value=("new", 4)),
            mock.patch.object(
                update_readme, "fetch_incremental_loc", return_value=(30, 10, 3)
            ) as incremental,
            mock.patch.object(update_readme, "fetch_repo_loc") as full_recount,
        ):
            result = update_readme.fetch_cached_repo_loc(
                "owner/repo", "U_1", "secret", cache
            )
        self.assertEqual(result, (150, 30, {
            "headOid": "new", "additions": 150, "deletions": 30,
        }))
        incremental.assert_called_once_with("owner/repo", "U_1", "secret", "old", "new", 4)
        full_recount.assert_not_called()

    @staticmethod
    def range_commit(sha, author="U_1", parents=1):
        return {"sha": sha, "author": {"node_id": author} if author else None,
                "parents": [{"sha": f"p{i}"} for i in range(parents)]}

    def test_incremental_loc_counts_own_non_merge_commits(self):
        commits = [
            self.range_commit("a1"),
            self.range_commit("b2", author="U_other"),
            self.range_commit("c3", parents=2),
            self.range_commit("d4", author=None),
            self.range_commit("e5"),
        ]
        stats = {"a1": (10, 1), "e5": (5, 4)}
        queries = []

        def fake_graphql(query, _variables, _token, _label):
            queries.append(query)
            found = re.findall(r'(c\d+): object\(oid: "(\w+)"\)', query)
            return {"repository": {
                alias: {"additions": stats[oid][0], "deletions": stats[oid][1]}
                for alias, oid in found
            }}

        with (
            mock.patch.object(update_readme, "gh", return_value=(200, {
                "ahead_by": 5, "behind_by": 0, "commits": commits,
            })),
            mock.patch.object(update_readme, "graphql", side_effect=fake_graphql),
        ):
            result = update_readme.fetch_incremental_loc(
                "owner/repo", "U_1", "secret", "old", "new", 5
            )
        self.assertEqual(result, (15, 5, 2))
        self.assertEqual(len(queries), 1)
        self.assertNotIn("b2", queries[0])
        self.assertNotIn("c3", queries[0])

    def test_rewritten_or_missing_base_falls_back_to_full_recount(self):
        cached = {"headOid": "old", "additions": 1, "deletions": 1}
        with mock.patch.object(update_readme, "gh", return_value=(200, {
            "ahead_by": 3, "behind_by": 2, "commits": [],
        })):
            self.assertIsNone(update_readme.advance_repo_loc(
                "owner/repo", "U_1", "secret", cached, "new"
            ))
        missing = urllib.error.HTTPError("https://api.github.com/x", 404,
                                         "Not Found", {}, io.BytesIO(b"{}"))
        with mock.patch.object(update_readme, "gh", side_effect=missing):
            self.assertIsNone(update_readme.advance_repo_loc(
                "owner/repo", "U_1", "secret", cached, "new"
            ))
        # A listing that comes back short is not exact either.
        with mock.patch.object(update_readme, "gh", return_value=(200, {
            "ahead_by": 3, "behind_by": 0, "commits": [],
        })):
            self.assertIsNone(update_readme.advance_repo_loc(
                "owner/repo", "U_1", "secret", cached, "new"
            ))

    def linear_history(self, order, side_branch=()):
        """A fake GitHub over a linear history; `side_branch` commits do not
        descend from `base`, the way an old branch merged late does not."""
        def fake_gh(path, _token):
            compare = re.match(
                r"/repos/owner/repo/compare/(\w+)\.\.\.(\w+)\?per_page=(\d+)&page=(\d+)",
                path,
            )
            if compare:
                base, head = compare.group(1), compare.group(2)
                per_page, page = int(compare.group(3)), int(compare.group(4))
                span = order[order.index(base) + 1:order.index(head) + 1]
                chunk = span[(page - 1) * per_page:page * per_page]
                return 200, {"ahead_by": len(span),
                             "behind_by": 1 if head in side_branch else 0,
                             "commits": [self.range_commit(sha) for sha in chunk]}
            listing = re.match(
                r"/repos/owner/repo/commits\?sha=(\w+)&per_page=1&page=(\d+)", path
            )
            if listing:
                index = order.index(listing.group(1)) - (int(listing.group(2)) - 1)
                return 200, [{"sha": order[index]}] if index >= 0 else []
            raise AssertionError(path)
        return fake_gh

    def test_long_backlog_advances_in_checkpointed_chunks(self):
        order = ["base"] + [f"c{i}" for i in range(1, 8)]
        saved = []

        def fake_graphql(query, _variables, _token, _label):
            return {"repository": {
                alias: {"additions": 10, "deletions": 1}
                for alias in re.findall(r"(c\d+): object", query)
            }}

        with (
            mock.patch.object(update_readme, "CHUNK_COMMITS", 3),
            mock.patch.object(update_readme, "COMPARE_PAGE", 2),
            mock.patch.object(update_readme, "gh", side_effect=self.linear_history(order)),
            mock.patch.object(update_readme, "graphql", side_effect=fake_graphql),
        ):
            result = update_readme.advance_repo_loc(
                "owner/repo", "U_1", "secret",
                {"headOid": "base", "additions": 100, "deletions": 50}, "c7",
                saved.append,
            )
        # Seven commits, each counted once across the three steps.
        self.assertEqual(result, (170, 57))
        self.assertEqual(saved, [
            {"headOid": "c3", "additions": 130, "deletions": 53},
            {"headOid": "c6", "additions": 160, "deletions": 56},
        ])

    def test_chunk_stop_must_descend_from_the_cached_head(self):
        order = ["base"] + [f"c{i}" for i in range(1, 8)]
        with (
            mock.patch.object(update_readme, "CHUNK_COMMITS", 3),
            mock.patch.object(update_readme, "gh",
                              side_effect=self.linear_history(order, side_branch=("c3",))),
        ):
            # c3 would be the natural stop but does not contain `base`.
            self.assertEqual(
                update_readme.next_step("owner/repo", "base", "c7", "secret"),
                ("c2", 2),
            )
        with (
            mock.patch.object(update_readme, "CHUNK_COMMITS", 3),
            mock.patch.object(update_readme, "COMPARE_LIMIT", 5),
            mock.patch.object(update_readme, "gh", side_effect=self.linear_history(
                order, side_branch=tuple(order[1:7]))),
        ):
            # No usable stop and the whole range is past the listing limit.
            self.assertIsNone(
                update_readme.next_step("owner/repo", "base", "c7", "secret")
            )

    def test_commit_stats_batch_shrinks_after_gateway_timeouts(self):
        oids = [f"{i:040x}" for i in range(50)]
        sizes = []

        def fake_graphql(query, _variables, _token, _label):
            aliases = re.findall(r"(c\d+): object", query)
            sizes.append(len(aliases))
            if len(sizes) == 1:
                raise RuntimeError("GitHub GraphQL stats unavailable: HTTP 502")
            return {"repository": {
                alias: {"additions": 2, "deletions": 1} for alias in aliases
            }}

        with mock.patch.object(update_readme, "graphql", side_effect=fake_graphql):
            result = update_readme.fetch_commit_stats("owner/repo", oids, "secret")
        self.assertEqual(result, (100, 50))
        self.assertEqual(sizes, [40, 10, 40])

    def test_rest_reads_retry_gateway_errors_then_fail(self):
        failure = RuntimeError("GitHub /repos/o/r/compare unavailable: HTTP 502")
        with (
            mock.patch.object(update_readme, "gh",
                              side_effect=[failure, (200, {"ok": True})]) as request,
            mock.patch.object(update_readme.time, "sleep"),
        ):
            self.assertEqual(update_readme.gh_read("/x", "secret"), (200, {"ok": True}))
        self.assertEqual(request.call_count, 2)
        with (
            mock.patch.object(update_readme, "gh", side_effect=[failure] * 4) as request,
            mock.patch.object(update_readme.time, "sleep"),
        ):
            with self.assertRaisesRegex(RuntimeError, "unavailable: HTTP 502"):
                update_readme.gh_read("/x", "secret")
        self.assertEqual(request.call_count, 4)

    def test_contributed_repository_timeout_uses_repositories_already_counted(self):
        summary = {"user": {"id": "U_1", "contributionsCollection": {
            "startedAt": "start", "endedAt": "end",
            "contributionCalendar": {"totalContributions": 10},
        }}}

        def fake_graphql(query, _variables, _token, label):
            if "repositoriesContributedTo" in query:
                raise RuntimeError(f"GitHub GraphQL {label} unavailable: HTTP 504")
            return summary

        def fake_gh(path, _token):
            if path == "/user":
                return 200, {"followers": 9}
            if path.startswith("/user/repos"):
                return 200, [{"full_name": "me/owned", "node_id": "R_owned"}]
            if path.startswith("/search/issues"):
                return 200, {"total_count": 10}
            if path.endswith("/languages"):
                return 200, {"Python": 100}
            raise AssertionError(path)

        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "loc.json"
            update_readme.save_loc_cache(cache_path, {
                "org/contributed": {"headOid": "head", "additions": 70, "deletions": 5},
            })
            with (
                mock.patch.object(update_readme, "gh", side_effect=fake_gh),
                mock.patch.object(update_readme, "graphql", side_effect=fake_graphql),
                mock.patch.object(update_readme, "fetch_repo_head", return_value="head"),
                mock.patch.object(update_readme, "fetch_repo_loc", return_value=(30, 1)),
            ):
                values = update_readme.fetch_stats("secret", loc_cache_path=cache_path)
                # With nothing counted yet there is no stand-in: fail instead.
                update_readme.save_loc_cache(cache_path, {})
                with self.assertRaisesRegex(RuntimeError, "unavailable: HTTP 504"):
                    update_readme.fetch_stats("secret", loc_cache_path=cache_path)
        self.assertEqual(values["loc_add"], "100")
        self.assertEqual(values["loc_del"], "6")

    def test_repository_ids_resolve_on_listing_failure(self):
        cache = {"R_one": {}, "old/style": {}}
        nodes = [{"id": "R_one", "nameWithOwner": "org/project"}]
        with mock.patch.object(update_readme, "graphql", return_value={"nodes": nodes}):
            self.assertEqual(update_readme.cached_repositories(cache, "secret"),
                             {"org/project": "R_one", "old/style": "old/style"})
            nodes[0] = None
            with self.assertRaisesRegex(RuntimeError, "could not resolve"):
                update_readme.cached_repositories(cache, "secret")

    def test_refresh_state_gates_same_day_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            state_path.write_text(
                '{"refreshedOn":"2026-07-14"}\n', encoding="utf-8"
            )

            self.assertTrue(
                update_readme.refreshed_today(
                    state_path, today=date(2026, 7, 14)
                )
            )
            self.assertFalse(
                update_readme.refreshed_today(
                    state_path, today=date(2026, 7, 15)
                )
            )

    def test_forks_count_toward_lines_but_not_the_language_bar(self):
        summary = {"user": {"id": "U_1", "contributionsCollection": {
            "startedAt": "start", "endedAt": "end",
            "contributionCalendar": {"totalContributions": 10},
        }}, "viewer": {"repositoriesContributedTo": {"nodes": []}}}

        def fake_gh(path, _token):
            if path == "/user":
                return 200, {"followers": 9}
            if path.startswith("/user/repos"):
                return 200, [{"full_name": "me/app", "node_id": "R_app", "fork": False},
                             {"full_name": "me/react-native", "node_id": "R_react-native", "fork": True}]
            if path.startswith("/search/issues"):
                return 200, {"total_count": 10}
            if path == "/repos/me/app/languages":
                return 200, {"Swift": 900}
            if path == "/repos/me/react-native/languages":
                return 200, {"C++": 5000, "Swift": 50}
            raise AssertionError(path)

        with tempfile.TemporaryDirectory() as directory:
            languages_path = Path(directory) / "languages.json"
            with (
                mock.patch.object(update_readme, "gh", side_effect=fake_gh),
                mock.patch.object(update_readme, "graphql", return_value=summary),
                mock.patch.object(update_readme, "fetch_repo_head", return_value="head"),
                mock.patch.object(update_readme, "fetch_repo_loc", return_value=(40, 5)),
            ):
                values = update_readme.fetch_stats(
                    "secret", language_stats_path=languages_path
                )
            languages = json.loads(languages_path.read_text(encoding="utf-8"))
        self.assertEqual(languages["languages"], [{"name": "Swift", "bytes": 900}])
        self.assertEqual(values["loc_add"], "80")

    def test_uptime_counts_whole_years_months_and_days(self):
        cases = {
            date(2026, 1, 19): "22 years, 0 months, 0 days",
            date(2026, 2, 20): "22 years, 1 month, 1 day",
            date(2026, 3, 1): "22 years, 1 month, 10 days",
            date(2026, 11, 18): "22 years, 9 months, 30 days",
            date(2027, 1, 18): "22 years, 11 months, 30 days",
            date(2028, 3, 1): "24 years, 1 month, 11 days",
        }
        for today, expected in cases.items():
            self.assertEqual(update_readme.uptime_string(today), expected, today)

    def test_metric_history_keeps_one_point_per_day(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.json"
            update_readme.record_metric_history(path, "2026-11-17T05:00:00.000Z", "100")
            update_readme.record_metric_history(path, "2026-11-18T05:00:00.000Z", "140")
            update_readme.record_metric_history(path, "2026-11-18T23:00:00.000Z", "150")
            history = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(history["downloads"], [
                {"date": "2026-11-17", "value": 100},
                {"date": "2026-11-18", "value": 150},
            ])
            # A damaged file starts over instead of failing the refresh.
            path.write_text("not json", encoding="utf-8")
            update_readme.record_metric_history(path, "2026-11-19T05:00:00.000Z", "160")
            history = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(history["downloads"], [{"date": "2026-11-19", "value": 160}])

    def test_trend_row_reports_the_gain_across_its_window(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "history.json"
            # 10 a day for 200 days: the 90-day window opens on an interpolated
            # value even though no point lands exactly on its first day.
            points = [
                {"date": (date(2026, 1, 1) + timedelta(days=day)).isoformat(),
                 "value": 1000 + day * 10}
                for day in range(0, 201, 4)
            ]
            history.write_text(json.dumps({"version": 1, "downloads": points}),
                               encoding="utf-8")
            subprocess.run(
                [sys.executable, str(ROOT / "tools" / "build_svg.py"),
                 "--output-dir", directory, "--history", str(history)],
                check=True, capture_output=True, cwd=ROOT,
            )
            svg = (Path(directory) / "dark_mode.svg").read_text(encoding="utf-8")
        self.assertIn("Downloads (90d)", svg)
        self.assertIn('id="trend_data">+900<', svg)
        line = re.search(r'<polyline id="trend_line" points="([^"]+)"', svg).group(1)
        xs = [float(pair.split(",")[0]) for pair in line.split()]
        ys = [float(pair.split(",")[1]) for pair in line.split()]
        self.assertEqual(xs, sorted(xs))
        self.assertEqual(ys, sorted(ys, reverse=True))
        self.assertGreater(min(xs), 318)
        self.assertLess(max(xs), 985)

    def test_svg_value_update_preserves_line_width(self):
        source = ROOT / "dark_mode.svg"
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "card.svg"
            target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
            update_readme.update_svg(
                target,
                {
                    "paid_data": "12,345+",
                    "contribution_data": "12,345",
                    "loc_add": "15,000,000",
                    "loc_del": "6,000,000",
                },
            )
            svg = target.read_text(encoding="utf-8")
            self.assertIn('id="paid_data">12,345+</tspan>', svg)
            self.assertIn('id="contribution_data">12,345</tspan>', svg)
            self.assertIn('class="addColor" id="loc_add">15,000,000</tspan>', svg)
            self.assertIn('class="delColor" id="loc_del">6,000,000</tspan>', svg)
            ET.parse(target)


if __name__ == "__main__":
    unittest.main()
