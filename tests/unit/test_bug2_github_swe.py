"""Reproduction & verification tests for Bug 2: Real GitHub open-source contribution pipeline."""
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from src.agents.specialized.swe_agent import SweAgentManager
from src.api.main import app


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _create_sample_git_repo_and_fork(tmp_path: Path):
    """Creates a real bare upstream repo with a failing test + CONTRIBUTING.md and a bare fork."""
    upstream_bare = tmp_path / "upstream.git"
    fork_bare = tmp_path / "fork.git"
    seed_work = tmp_path / "seed_work"

    _git(tmp_path, "init", "--bare", "-b", "main", str(upstream_bare))
    _git(tmp_path, "clone", str(upstream_bare), str(seed_work))
    _git(seed_work, "config", "user.email", "maintainer@example.com")
    _git(seed_work, "config", "user.name", "Maintainer")

    (seed_work / "CONTRIBUTING.md").write_text(
        "# Contributing\n\nPlease run `pytest` before opening a PR. Sign the CLA.\n",
        encoding="utf-8",
    )
    (seed_work / "calc.py").write_text(
        "def divide(a, b):\n"
        "    # BUG: missing zero check causes ZeroDivisionError\n"
        "    return a / b\n",
        encoding="utf-8",
    )
    (seed_work / "test_calc.py").write_text(
        "import pytest\n"
        "from calc import divide\n\n"
        "def test_divide_basic():\n"
        "    assert divide(10, 2) == 5\n\n"
        "def test_divide_by_zero_raises_value_error():\n"
        "    with pytest.raises(ValueError, match='zero'):\n"
        "        divide(10, 0)\n",
        encoding="utf-8",
    )
    _git(seed_work, "add", ".")
    _git(seed_work, "commit", "-m", "Initial commit with failing test")
    _git(seed_work, "push", "origin", "main")

    _git(tmp_path, "clone", "--bare", str(upstream_bare), str(fork_bare))
    return upstream_bare, fork_bare


class TestBug2GitHubSweReproduction:
    def test_get_swe_user_endpoint_supports_get_with_header_and_env_token(self, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_env_placeholder_token_1234567890")
        client = TestClient(app)

        mock_resp = Mock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "login": "contributor-dev",
            "name": "Contributor",
            "avatar_url": "https://avatars.githubusercontent.com/u/1",
        }
        mock_resp.headers = {"X-OAuth-Scopes": "public_repo, read:user"}

        with patch("requests.get", return_value=mock_resp):
            resp = client.get("/api/swe/user")

        assert resp.status_code == 200
        assert resp.json()["authenticated"] is True
        assert resp.json()["login"] == "contributor-dev"

    def test_swe_agent_clones_reads_contributing_fixes_runs_tests_pushes_fork_opens_pr(self, tmp_path, monkeypatch):
        upstream_bare, fork_bare = _create_sample_git_repo_and_fork(tmp_path)
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_test_placeholder_token_1234567890")

        manager = SweAgentManager(
            store_path=tmp_path / "swe_runs.json",
            workspaces_dir=tmp_path / "workspaces",
        )

        def mock_get(url, headers=None, timeout=10.0, **kwargs):
            resp = Mock()
            if url.endswith("/user"):
                resp.status_code = 200
                resp.json.return_value = {"login": "fork-contributor"}
                resp.headers = {"X-OAuth-Scopes": "public_repo"}
                return resp
            if "/issues/42" in url:
                resp.status_code = 200
                resp.json.return_value = {
                    "number": 42,
                    "state": "open",
                    "title": "divide() should raise ValueError when dividing by zero",
                    "body": "In calc.py, divide(10, 0) raises ZeroDivisionError instead of ValueError('Cannot divide by zero').",
                    "assignees": [],
                }
                return resp
            if url.endswith("/repos/acme/sample-math"):
                resp.status_code = 200
                resp.json.return_value = {"default_branch": "main"}
                return resp
            resp.status_code = 404
            resp.text = "Not found"
            return resp

        def mock_post(url, headers=None, json=None, timeout=10.0, **kwargs):
            resp = Mock()
            if url.endswith("/repos/acme/sample-math/forks"):
                resp.status_code = 202
                resp.json.return_value = {
                    "full_name": "fork-contributor/sample-math",
                    "clone_url": str(fork_bare),
                }
                return resp
            if url.endswith("/repos/acme/sample-math/pulls"):
                resp.status_code = 201
                resp.json.return_value = {
                    "number": 88,
                    "html_url": "https://github.com/acme/sample-math/pull/88",
                    "title": json["title"],
                    "head": {"ref": json["head"]},
                    "base": {"ref": json["base"]},
                }
                return resp
            resp.status_code = 400
            resp.text = "Unexpected POST"
            return resp

        # Provide a deterministic coding fixer simulating the SWE LLM coder step
        def sample_fixer(workspace: Path, issue: dict, contributing_text: str) -> dict:
            assert "Sign the CLA" in contributing_text
            target = workspace / "calc.py"
            target.write_text(
                "def divide(a, b):\n"
                "    if b == 0:\n"
                "        raise ValueError('Cannot divide by zero')\n"
                "    return a / b\n",
                encoding="utf-8",
            )
            return {
                "target_file": "calc.py",
                "reasoning": "Added zero-divisor guard raising ValueError per issue #42.",
            }

        with patch("requests.get", side_effect=mock_get), patch("requests.post", side_effect=mock_post):
            run = manager.start_resolution(
                issue_url="https://github.com/acme/sample-math/issues/42",
                auto_pr=True,
                require_approval=False,
                clone_url_override=str(upstream_bare),
                fork_url_override=str(fork_bare),
                fixer_fn=sample_fixer,
            )

        assert run.status == "completed"
        assert run.pr_url == "https://github.com/acme/sample-math/pull/88"
        assert run.pr_number == 88
        assert run.is_merged is False  # PR is opened, not falsely marked merged
        assert run.cla_required is True
        assert "calc.py" in run.diff
        assert "ValueError" in run.diff
        assert run.branch_name.startswith("fix/issue-42")

        # Verify branch actually landed on the fork bare repo and NOT on upstream main
        fork_branches = _git(fork_bare, "branch")
        assert run.branch_name in fork_branches
        upstream_branches = _git(upstream_bare, "branch")
        assert run.branch_name not in upstream_branches

    def test_swe_agent_blocks_when_issue_assigned_or_no_github_token(self, tmp_path, monkeypatch):
        upstream_bare, fork_bare = _create_sample_git_repo_and_fork(tmp_path)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)

        manager = SweAgentManager(
            store_path=tmp_path / "swe_runs.json",
            workspaces_dir=tmp_path / "workspaces",
        )

        def mock_get(url, headers=None, timeout=10.0, **kwargs):
            resp = Mock()
            if "/issues/42" in url:
                resp.status_code = 200
                resp.json.return_value = {
                    "number": 42,
                    "state": "open",
                    "title": "Some assigned issue",
                    "body": "Details",
                    "assignees": [{"login": "someone-else"}],
                }
                return resp
            resp.status_code = 404
            return resp

        with patch("requests.get", side_effect=mock_get):
            run = manager.start_resolution(
                issue_url="https://github.com/acme/sample-math/issues/42",
                github_token=None,
                auto_pr=True,
                require_approval=False,
                clone_url_override=str(upstream_bare),
            )

        # Without a GitHub token (and/or assigned issue), it must NOT fabricate a fake PR URL
        assert run.pr_url is None
        assert run.status == "failed"

    def test_swe_agent_iterates_when_tests_fail_and_succeeds_after_llm_repair(self, tmp_path, monkeypatch):
        upstream_bare, fork_bare = _create_sample_git_repo_and_fork(tmp_path)
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_test_placeholder_token_1234567890")

        manager = SweAgentManager(
            store_path=tmp_path / "swe_runs.json",
            workspaces_dir=tmp_path / "workspaces",
        )

        def mock_get(url, headers=None, timeout=10.0, **kwargs):
            resp = Mock()
            if url.endswith("/user"):
                resp.status_code = 200
                resp.json.return_value = {"login": "fork-contributor"}
                resp.headers = {}
                return resp
            if "/issues/42" in url:
                resp.status_code = 200
                resp.json.return_value = {
                    "number": 42,
                    "state": "open",
                    "title": "divide() should raise ValueError when dividing by zero",
                    "body": "Fix calc.py divide(10, 0)",
                    "assignees": [],
                }
                return resp
            resp.status_code = 200
            resp.json.return_value = {"default_branch": "main"}
            return resp

        def mock_post(url, headers=None, json=None, timeout=10.0, **kwargs):
            resp = Mock()
            if url.endswith("/forks"):
                resp.status_code = 201
                resp.json.return_value = {"full_name": "fork-contributor/sample-math", "clone_url": str(fork_bare)}
                return resp
            resp.status_code = 201
            resp.json.return_value = {
                "number": 91,
                "html_url": "https://github.com/acme/sample-math/pull/91",
                "title": json["title"],
            }
            return resp

        # Mock coder gateway: attempt 1 returns wrong exception type (TypeError), attempt 2 fixes to ValueError
        mock_gw = Mock()
        resp1 = Mock()
        resp1.text = (
            '{"target_file": "calc.py", "reasoning": "Attempt 1", '
            '"edits": [{"file": "calc.py", "search": "    return a / b", '
            '"replace": "    if b == 0:\\n        raise TypeError(\'zero\')\\n    return a / b"}]}'
        )
        resp2 = Mock()
        resp2.text = (
            '{"target_file": "calc.py", "reasoning": "Attempt 2 fixed ValueError", '
            '"edits": [{"file": "calc.py", "search": "        raise TypeError(\'zero\')", '
            '"replace": "        raise ValueError(\'Cannot divide by zero\')"}]}'
        )
        mock_gw.generate.side_effect = [resp1, resp2]

        with patch("requests.get", side_effect=mock_get), patch("requests.post", side_effect=mock_post):
            run = manager.start_resolution(
                issue_url="https://github.com/acme/sample-math/issues/42",
                auto_pr=True,
                require_approval=False,
                clone_url_override=str(upstream_bare),
                fork_url_override=str(fork_bare),
                gateway=mock_gw,
            )

        assert mock_gw.generate.call_count == 2
        assert run.status == "completed"
        assert run.pr_url == "https://github.com/acme/sample-math/pull/91"
        assert "ValueError" in run.diff
