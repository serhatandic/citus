"""Scenario tests for syncing CI versions from citusdata/the-process."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import sync_ci_versions  # noqa: E402

CITUS = "citusdata/citus"
THE_PROCESS = "citusdata/the-process"
CI_VERSIONS = ".github/ci-versions.json"
SEC_BRANCH = "automation/dependency-security-sync"
OLD_SHA = "68a2654184b1eb8a8ebe4b4b231108676e31de42"
NEW_SHA = "abcdef1234567890abcdef1234567890abcdef12"
DEV_SHA = "1234567890abcdef1234567890abcdef12345678"


def _branch_config(
    line="master",
    sha=OLD_SHA,
    image_suffix="-v68a2654",
    postgres=None,
    default_pg_major="18",
    tools_version="0.8.33",
):
    return {
        "the_process_branch": line,
        "the_process_sha": sha,
        "image_suffix": image_suffix,
        "postgres": postgres or {"17": "17.12", "18": "18.7", "19": "19.0"},
        "default_pg_major": default_pg_major,
        "style_checker_tools_version": tools_version,
    }


def _the_process_versions(
    line="master",
    postgres=None,
    default_pg_major="18",
    upgrade_test_pg=None,
    tools_version="0.8.33",
):
    return {
        "line": line,
        "postgres": postgres or {"17": "17.13", "18": "18.8", "19": "19.1"},
        "default_pg_major": default_pg_major,
        "upgrade_test_pg": (
            upgrade_test_pg if upgrade_test_pg is not None else ["17", "18"]
        ),
        "upgrade_from": {"17": ["v13.4.0"], "18": ["v14.2.0"]},
        "style_checker_tools_version": tools_version,
    }


class _FakeGitHubClient:
    def __init__(self, files=None, branches=None, open_prs=None, compare_results=None):
        self.files = files or {}
        self.branches = branches or {}
        self.open_prs = open_prs or []
        self.compare_results = compare_results or {}

    def fetch_file(self, repo, file_path, ref):
        return self.files.get((repo, file_path, ref))

    def list_branches(self, repo):
        return list(self.branches.get(repo, []))

    def compare_commits(self, repo, base_sha, head_sha):
        return self.compare_results[(repo, base_sha, head_sha)]

    def list_open_prs(self, repo, head_branch, base_branch=None):
        return [
            pr
            for pr in self.open_prs
            if pr["head"]["ref"] == head_branch
            and (not base_branch or pr["base"]["ref"] == base_branch)
        ]


def _write_repo_config(repo_dir, config):
    github_dir = Path(repo_dir) / ".github"
    github_dir.mkdir(parents=True, exist_ok=True)
    (github_dir / "ci-versions.json").write_text(
        json.dumps(config) + "\n", encoding="utf-8"
    )


def _read_repo_config(repo_dir):
    return json.loads((Path(repo_dir) / CI_VERSIONS).read_text(encoding="utf-8"))


class SyncCiVersionsTests(unittest.TestCase):
    def test_release_sync_opens_pr_for_each_matching_branch(self):
        versions = _the_process_versions(line="release-14")
        client = _FakeGitHubClient(
            files={
                (THE_PROCESS, "versions.json", NEW_SHA): json.dumps(versions),
                (CITUS, CI_VERSIONS, "release-14.0"): json.dumps(
                    _branch_config(line="release-14")
                ),
                (CITUS, CI_VERSIONS, "release-14.1"): json.dumps(
                    _branch_config(line="release-14")
                ),
            },
            branches={CITUS: ["release-14.0", "release-14.1"]},
            compare_results={(THE_PROCESS, OLD_SHA, NEW_SHA): "ahead"},
        )
        inspected = []
        dispatch = sync_ci_versions.validate_dispatch_inputs(
            "citus-ci-images-ready", "release-14", NEW_SHA, "-vabcdef1"
        )

        plan = sync_ci_versions.discover_sync_targets(
            client, CITUS, dispatch, inspect_image=inspected.append
        )

        self.assertEqual(
            [t["base_branch"] for t in plan["targets"]],
            ["release-14.1", "release-14.0"],
        )
        self.assertIn(
            "ghcr.io/citusdata/pgupgradetester:17.13-18.8-19.1-vabcdef1", inspected
        )
        self.assertIn("ghcr.io/citusdata/citusupgradetester:18.8-vabcdef1", inspected)
        self.assertIn("ghcr.io/citusdata/stylechecker:0.8.33-vabcdef1", inspected)

        with tempfile.TemporaryDirectory() as tmpdir:
            _write_repo_config(tmpdir, _branch_config(line="release-14"))
            outputs = sync_ci_versions.apply_sync_target(
                client, CITUS, tmpdir, dispatch, plan["targets"][0], versions=versions
            )
            updated = _read_repo_config(tmpdir)

        self.assertEqual(outputs["open_pr"], "true")
        self.assertEqual(outputs["pr_branch"], "automation/ci-versions-release-14.1")
        self.assertEqual(updated["image_suffix"], "-vabcdef1")
        self.assertEqual(
            updated["postgres"], {"17": "17.13", "18": "18.8", "19": "19.1"}
        )

    def test_branches_tracking_another_line_are_skipped(self):
        client = _FakeGitHubClient(
            files={
                (THE_PROCESS, "versions.json", NEW_SHA): json.dumps(
                    _the_process_versions(line="master")
                ),
                (CITUS, CI_VERSIONS, "main"): json.dumps(_branch_config(line="master")),
                (CITUS, CI_VERSIONS, "release-14.0"): json.dumps(
                    _branch_config(line="release-14")
                ),
            },
            branches={CITUS: ["main", "release-14.0", "release-12.1", "feature/other"]},
        )
        dispatch = sync_ci_versions.validate_dispatch_inputs(
            "citus-ci-images-ready", "master", NEW_SHA, "-vabcdef1"
        )

        plan = sync_ci_versions.discover_sync_targets(
            client, CITUS, dispatch, inspect_image=lambda _: None
        )

        self.assertEqual([t["base_branch"] for t in plan["targets"]], ["main"])

    def test_going_backwards_is_refused(self):
        dispatch = sync_ci_versions.validate_dispatch_inputs(
            "citus-ci-images-ready", "master", NEW_SHA, "-vabcdef1"
        )
        target = {
            "mode": "pull_request",
            "base_branch": "main",
            "checkout_branch": "main",
        }
        versions = _the_process_versions()

        for status in ("behind", "diverged"):
            with self.subTest(compare_status=status):
                client = _FakeGitHubClient(
                    compare_results={(THE_PROCESS, OLD_SHA, NEW_SHA): status}
                )
                with tempfile.TemporaryDirectory() as tmpdir:
                    _write_repo_config(tmpdir, _branch_config())
                    with self.assertRaises(ValueError):
                        sync_ci_versions.apply_sync_target(
                            client, CITUS, tmpdir, dispatch, target, versions=versions
                        )

        newer_pr_sha = "fedcba0987654321fedcba0987654321fedcba09"
        pr_branch = "automation/ci-versions-main"
        open_pr_client = _FakeGitHubClient(
            files={
                (CITUS, CI_VERSIONS, pr_branch): json.dumps(
                    _branch_config(sha=newer_pr_sha, image_suffix="-vfedcba0")
                )
            },
            open_prs=[{"head": {"ref": pr_branch}, "base": {"ref": "main"}}],
            compare_results={
                (THE_PROCESS, OLD_SHA, NEW_SHA): "ahead",
                (THE_PROCESS, newer_pr_sha, NEW_SHA): "behind",
            },
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_repo_config(tmpdir, _branch_config())
            with self.assertRaises(ValueError):
                sync_ci_versions.apply_sync_target(
                    open_pr_client, CITUS, tmpdir, dispatch, target, versions=versions
                )

    def test_pg_major_change_is_refused(self):
        dispatch = sync_ci_versions.validate_dispatch_inputs(
            "citus-ci-images-ready", "master", NEW_SHA, "-vabcdef1"
        )
        target = {
            "mode": "pull_request",
            "base_branch": "main",
            "checkout_branch": "main",
        }
        major_change = _the_process_versions(
            postgres={"18": "18.8", "19": "19.1", "20": "20.0"},
            upgrade_test_pg=["18"],
        )
        client = _FakeGitHubClient(
            compare_results={(THE_PROCESS, OLD_SHA, NEW_SHA): "ahead"}
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            _write_repo_config(tmpdir, _branch_config())
            with self.assertRaisesRegex(ValueError, "manual PR"):
                sync_ci_versions.apply_sync_target(
                    client, CITUS, tmpdir, dispatch, target, versions=major_change
                )

    def test_missing_image_stops_sync(self):
        missing = "ghcr.io/citusdata/failtester:18.8-vabcdef1"
        failed = subprocess.CompletedProcess(
            args=["docker", "buildx", "imagetools", "inspect", missing],
            returncode=1,
            stdout="",
            stderr="not found",
        )
        with mock.patch("subprocess.run", return_value=failed):
            with self.assertRaisesRegex(RuntimeError, missing):
                sync_ci_versions.verify_images_exist([missing])

    def test_open_security_pr_with_container_only_changes_gets_direct_update(self):
        same_versions = _the_process_versions(
            postgres={"17": "17.12", "18": "18.7", "19": "19.0"}
        )
        client = _FakeGitHubClient(
            files={
                (THE_PROCESS, "versions.json", NEW_SHA): json.dumps(same_versions),
                (CITUS, CI_VERSIONS, "main"): json.dumps(_branch_config()),
                (CITUS, CI_VERSIONS, SEC_BRANCH): json.dumps(
                    _branch_config(image_suffix="-dev-1234567")
                ),
            },
            branches={CITUS: ["main"]},
            open_prs=[{"head": {"ref": SEC_BRANCH}, "base": {"ref": "main"}}],
            compare_results={(THE_PROCESS, OLD_SHA, NEW_SHA): "ahead"},
        )
        dispatch = sync_ci_versions.validate_dispatch_inputs(
            "citus-ci-images-ready", "master", NEW_SHA, "-vabcdef1"
        )
        plan = sync_ci_versions.discover_sync_targets(
            client, CITUS, dispatch, inspect_image=lambda _: None
        )
        self.assertEqual(plan["targets"][0]["mode"], "direct_security_sync")

        git_calls = []
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_repo_config(tmpdir, _branch_config(image_suffix="-dev-1234567"))
            outputs = sync_ci_versions.apply_sync_target(
                client,
                CITUS,
                tmpdir,
                dispatch,
                plan["targets"][0],
                versions=same_versions,
                run_git=lambda _, args: git_calls.append(args),
            )
            updated = _read_repo_config(tmpdir)

        self.assertEqual(outputs, {"open_pr": "false", "changed": "true"})
        self.assertEqual(updated["image_suffix"], "-vabcdef1")
        self.assertEqual(updated["the_process_sha"], NEW_SHA)
        self.assertIn(["push", "origin", f"HEAD:refs/heads/{SEC_BRANCH}"], git_calls)
        for args in git_calls:
            self.assertNotIn("--force", args)

    def test_branch_sync_updates_only_image_suffix_on_security_branch(self):
        with self.assertRaises(ValueError):
            sync_ci_versions.validate_dispatch_inputs(
                "citus-ci-branch-sync", "master", DEV_SHA, "-dev-1234567", "main"
            )

        dispatch = sync_ci_versions.validate_dispatch_inputs(
            "citus-ci-branch-sync", "master", DEV_SHA, "-dev-1234567", SEC_BRANCH
        )
        client = _FakeGitHubClient(
            files={(CITUS, CI_VERSIONS, SEC_BRANCH): json.dumps(_branch_config())},
            open_prs=[{"head": {"ref": SEC_BRANCH}, "base": {"ref": "main"}}],
        )
        plan = sync_ci_versions.discover_sync_targets(client, CITUS, dispatch)
        self.assertEqual(plan["targets"][0]["mode"], "direct_dev_sync")

        git_calls = []
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_repo_config(tmpdir, _branch_config())
            outputs = sync_ci_versions.apply_sync_target(
                client,
                CITUS,
                tmpdir,
                dispatch,
                plan["targets"][0],
                run_git=lambda _, args: git_calls.append(args),
            )
            updated = _read_repo_config(tmpdir)

        self.assertEqual(outputs, {"open_pr": "false", "changed": "true"})
        self.assertEqual(updated["image_suffix"], "-dev-1234567")
        self.assertEqual(updated["the_process_sha"], OLD_SHA)
        self.assertIn(["push", "origin", f"HEAD:refs/heads/{SEC_BRANCH}"], git_calls)

    def test_branch_sync_without_open_security_pr_does_nothing(self):
        dispatch = sync_ci_versions.validate_dispatch_inputs(
            "citus-ci-branch-sync", "master", DEV_SHA, "-dev-1234567", SEC_BRANCH
        )
        plan = sync_ci_versions.discover_sync_targets(
            _FakeGitHubClient(open_prs=[]), CITUS, dispatch
        )
        self.assertEqual(plan["targets"], [])

    def test_devcontainer_pgenv_lines_are_updated(self):
        dockerfile = (
            "FROM base AS pg17\n"
            'RUN MAKEFLAGS="-j $(nproc)" pgenv build 17.7\n'
            "FROM base AS pg18\n"
            'RUN MAKEFLAGS="-j $(nproc)" pgenv build 18.3\n'
            "RUN pgenv switch 18.3\n"
        )
        updated = sync_ci_versions.update_devcontainer_dockerfile(
            dockerfile,
            {"17": "17.13", "18": "18.8", "19": "19.1"},
            default_pg_major="18",
        )
        self.assertIn("pgenv build 17.13", updated)
        self.assertIn("pgenv build 18.8", updated)
        self.assertIn("pgenv switch 18.8", updated)

        unbuilt_default = sync_ci_versions.update_devcontainer_dockerfile(
            dockerfile,
            {"17": "17.13", "18": "18.8", "19": "19.1"},
            default_pg_major="19",
        )
        self.assertIn("pgenv switch 18.8", unbuilt_default)


if __name__ == "__main__":
    unittest.main()
