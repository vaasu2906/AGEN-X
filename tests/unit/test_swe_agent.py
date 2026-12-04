"""Unit tests for Autonomous SWE Agent."""
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from src.agents.specialized.swe_agent import SweAgentManager


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True
    ).stdout.strip()


def _setup_repo_and_fork(tmp_path: Path):
    upstream = tmp_path / "upstream.git"
    fork = tmp_path / "fork.git"
    seed = tmp_path / "seed"
    _git(tmp_path, "init", "--bare", "-b", "main", str(upstream))
    _git(tmp_path, "clone", str(upstream), str(seed))
    _git(seed, "config", "user.email", "owner@example.com")
    _git(seed, "config", "user.name", "Owner")
    (seed / "app.py").write_text("def greet(name):\n    return 'hi ' + name\n", encoding="utf-8")
    (seed / "test_app.py").write_text(
        "from app import greet\n\ndef test_greet():\n    assert greet('world') == 'hello world'\n",
        encoding="utf-8",
    )
    _git(seed, "add", ".")
    _git(seed, "commit", "-m", "seed repo")
    _git(seed, "push", "origin", "main")
    _git(tmp_path, "clone", "--bare", str(upstream), str(fork))
    return upstream, fork


class TestSweAgentManager:
    @pytest.fixture
    def manager(self, tmp_path):
        return SweAgentManager(
            store_path=tmp_path / "swe_runs.json",
            workspaces_dir=tmp_path / "workspaces",
        )

    def test_parse_issue_url(self, manager):
        owner, repo, num = manager.parse_issue_url("https://github.com/org/project/issues/123")
        assert owner == "org"
        assert repo == "project"
        assert num == 123

    def test_invalid_issue_url_raises(self, manager):
        with pytest.raises(ValueError):
            manager.parse_issue_url("https://google.com/not-a-repo")

    def test_check_github_user_no_token(self, manager, monkeypatch):
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        res = manager.check_github_user(None)
        assert res["authenticated"] is False

    def test_check_github_user_valid(self, manager):
        mock_resp = Mock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "login": "octocat",
            "name": "Mona",
            "avatar_url": "https://avatars.githubusercontent.com/u/583231",
        }
        mock_resp.headers = {"X-OAuth-Scopes": "repo, read:user"}
        with patch("requests.get", return_value=mock_resp):
            res = manager.check_github_user("ghp_validToken")
            assert res["authenticated"] is True
            assert res["login"] == "octocat"

    def test_hitl_approval_flow_pushes_to_fork_and_opens_pr(self, manager, tmp_path):
        upstream, fork = _setup_repo_and_fork(tmp_path)

        def mock_get(url, headers=None, timeout=10.0, **kwargs):
            resp = Mock()
            if url.endswith("/user"):
                resp.status_code = 200
                resp.json.return_value = {"login": "dev-user"}
                resp.headers = {"X-OAuth-Scopes": "public_repo"}
                return resp
            if "/issues/7" in url:
                resp.status_code = 200
                resp.json.return_value = {
                    "number": 7,
                    "state": "open",
                    "title": "greet should return hello",
                    "body": "Fix greet()",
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
                resp.json.return_value = {"full_name": "dev-user/demo", "clone_url": str(fork)}
                return resp
            resp.status_code = 201
            resp.json.return_value = {
                "number": 99,
                "html_url": "https://github.com/org/demo/pull/99",
                "title": json["title"],
            }
            return resp

        def fixer(ws: Path, issue: dict, contributing: str) -> dict:
            (ws / "app.py").write_text("def greet(name):\n    return 'hello ' + name\n", encoding="utf-8")
            return {"target_file": "app.py", "reasoning": "Changed hi to hello"}

        with patch("requests.get", side_effect=mock_get), patch("requests.post", side_effect=mock_post):
            run = manager.start_resolution(
                issue_url="https://github.com/org/demo/issues/7",
                github_token="ghp_test_token_1234567890",
                require_approval=True,
                clone_url_override=str(upstream),
                fork_url_override=str(fork),
                fixer_fn=fixer,
            )
            assert run.status == "awaiting_approval"
            assert run.pr_url is None  # Not pushed until human approves
            assert run.steps[6]["status"] == "awaiting_approval"

            approved = manager.approve_run(run.run_id, auto_merge=False)
            assert approved.status == "completed"
            assert approved.pr_url == "https://github.com/org/demo/pull/99"
            assert approved.steps[6]["status"] == "completed"
            assert approved.steps[7]["status"] == "completed"

    def test_rejection_cancels_before_push(self, manager, tmp_path):
        upstream, fork = _setup_repo_and_fork(tmp_path)

        def mock_get(url, headers=None, timeout=10.0, **kwargs):
            resp = Mock()
            if url.endswith("/user"):
                resp.status_code = 200
                resp.json.return_value = {"login": "dev-user"}
                resp.headers = {}
                return resp
            if "/issues/7" in url:
                resp.status_code = 200
                resp.json.return_value = {"number": 7, "state": "open", "title": "Fix greet", "body": "", "assignees": []}
                return resp
            resp.status_code = 200
            resp.json.return_value = {"default_branch": "main"}
            return resp

        def mock_post(url, headers=None, json=None, timeout=10.0, **kwargs):
            resp = Mock()
            resp.status_code = 201
            resp.json.return_value = {"full_name": "dev-user/demo", "clone_url": str(fork)}
            return resp

        def fixer(ws: Path, issue: dict, contributing: str) -> dict:
            (ws / "app.py").write_text("def greet(name):\n    return 'hello ' + name\n", encoding="utf-8")
            return {"target_file": "app.py", "reasoning": "Changed hi to hello"}

        with patch("requests.get", side_effect=mock_get), patch("requests.post", side_effect=mock_post):
            run = manager.start_resolution(
                issue_url="https://github.com/org/demo/issues/7",
                github_token="ghp_test_token_1234567890",
                require_approval=True,
                clone_url_override=str(upstream),
                fork_url_override=str(fork),
                fixer_fn=fixer,
            )

        rejected = manager.reject_run(run.run_id, reason="Needs different approach")
        assert rejected.status == "failed"
        assert rejected.pr_url is None
        assert rejected.steps[6]["status"] == "failed"
