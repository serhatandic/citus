"""Scenario tests for the `gh api` wrapper."""

import json
import sys
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import github_api  # noqa: E402


class GitHubApiTests(unittest.TestCase):
    def test_fetch_file_returns_raw_content_or_none_on_404(self):
        calls = []

        def fake_gh(args):
            calls.append(args)
            if "ref=old" in args[-1]:
                return 1, "", "gh: Not Found (HTTP 404)\n"
            return 0, '{"default_pg_major": "18"}\n', ""

        client = github_api.GitHubClient(run_gh=fake_gh)
        content = client.fetch_file(
            "citusdata/citus", ".github/ci-versions.json", "release-14.0"
        )
        self.assertEqual(content, '{"default_pg_major": "18"}\n')
        self.assertEqual(
            calls[0],
            [
                "-H",
                "Accept: application/vnd.github.raw+json",
                "repos/citusdata/citus/contents/.github/ci-versions.json"
                "?ref=release-14.0",
            ],
        )
        self.assertIsNone(
            client.fetch_file("citusdata/citus", ".github/ci-versions.json", "old")
        )

    def test_fetch_file_raises_on_non_404_errors(self):
        client = github_api.GitHubClient(
            run_gh=lambda _: (1, "", "gh: API rate limit exceeded (HTTP 403)\n")
        )
        with self.assertRaises(github_api.GitHubApiError):
            client.fetch_file("citusdata/citus", ".github/ci-versions.json", "main")

    def test_list_branches_flattens_slurped_pages(self):
        pages = [
            [{"name": "main"}, {"name": "release-14.0"}],
            [{"name": "release-13.2"}],
        ]
        calls = []

        def fake_gh(args):
            calls.append(args)
            return 0, json.dumps(pages), ""

        client = github_api.GitHubClient(run_gh=fake_gh)
        branches = client.list_branches("citusdata/citus")

        self.assertEqual(branches, ["main", "release-14.0", "release-13.2"])
        self.assertEqual(
            calls[0],
            ["--paginate", "--slurp", "repos/citusdata/citus/branches?per_page=100"],
        )

    def test_compare_commits_and_list_open_prs_build_expected_endpoints(self):
        calls = []

        def fake_gh(args):
            calls.append(args)
            if "compare" in args[0]:
                return 0, json.dumps({"status": "ahead"}), ""
            return 0, json.dumps([{"number": 9001, "base": {"ref": "main"}}]), ""

        client = github_api.GitHubClient(run_gh=fake_gh)
        self.assertEqual(
            client.compare_commits("citusdata/the-process", "aaa", "bbb"), "ahead"
        )
        self.assertEqual(calls[0], ["repos/citusdata/the-process/compare/aaa...bbb"])

        prs = client.list_open_prs(
            "citusdata/citus",
            "automation/dependency-security-sync",
            base_branch="main",
        )
        self.assertEqual(len(prs), 1)
        self.assertIn(
            "head=citusdata%3Aautomation%2Fdependency-security-sync", calls[1][0]
        )
        self.assertIn("base=main", calls[1][0])


if __name__ == "__main__":
    unittest.main()
