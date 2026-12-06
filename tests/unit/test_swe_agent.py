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

    def test_large_repo_test_detection_skips_full_suite_or_targets_issue(self, tmp_path):
        ws = tmp_path / "big_repo"
        ws.mkdir()
        (ws / ".git").mkdir()
        (ws / ".git" / "test_ignored.py").write_text("assert False\n", encoding="utf-8")
        tests_dir = ws / "tests"
        tests_dir.mkdir()
        for i in range(45):
            (tests_dir / f"test_mod_{i}.py").write_text("def test_ok(): pass\n", encoding="utf-8")
        (tests_dir / "test_contribution_stats.py").write_text("def test_stats(): pass\n", encoding="utf-8")

        # Targeted issue keyword -> runs only matching test file(s)
        cmd, _ = SweAgentManager._detect_test_command(
            ws, "", issue_title="Acceptance failure in contribution-stats badge", issue_body=""
        )
        assert cmd is not None
        assert any("test_contribution_stats.py" in part for part in cmd)

        # Unmatched acceptance spec on huge repo -> skips slow full-repo pytest
        cmd_none, note = SweAgentManager._detect_test_command(
            ws, "", issue_title="Unrelated UI button spacing", issue_body=""
        )
        assert cmd_none is None
        assert "Large repository" in note

        # Generic Oppia paths/words inside issue body must not trigger unrelated controller/domain tests
        ctrl_dir = ws / "core" / "controllers"
        ctrl_dir.mkdir(parents=True)
        (ctrl_dir / "android_platform_handlers_test.py").write_text("def test_x(): pass\n", encoding="utf-8")
        (ctrl_dir / "oppia_root_test.py").write_text("def test_y(): pass\n", encoding="utf-8")
        cmd_oppia, note_oppia = SweAgentManager._detect_test_command(
            ws,
            "",
            issue_title="[Acceptance CI Failure]: practice-question-reviewer/view-contribution-stats-and-badges-earned",
            issue_body="Acceptance test failure in oppia android platform handler controller.",
        )
        assert cmd_oppia is None
        assert "Large repository" in note_oppia

    def test_orphaned_running_run_recovers_on_load_and_cancel_works(self, tmp_path):
        import json as _json
        from src.agents.specialized.swe_agent import SweRun

        store = tmp_path / "swe_runs.json"
        orphan = SweRun(
            run_id="swe_orphan1",
            issue_url="https://github.com/org/repo/issues/9",
            owner="org",
            repo="repo",
            issue_number=9,
            status="running",
        )
        orphan.set_step("reproduce_bug", "in_progress", "Scanning...")
        store.write_text(_json.dumps([orphan.to_dict()]), encoding="utf-8")

        reloaded = SweAgentManager(store_path=store, workspaces_dir=tmp_path / "ws")
        recovered = reloaded.get_run("swe_orphan1")
        assert recovered is not None
        assert recovered.status == "failed"
        assert recovered.steps[3]["status"] == "failed"

        # Cancel an active run cleanly
        active = SweRun(
            run_id="swe_active1",
            issue_url="https://github.com/org/repo/issues/10",
            owner="org",
            repo="repo",
            issue_number=10,
            status="running",
        )
        active.set_step("reproduce_bug", "in_progress", "Scanning...")
        reloaded._runs[active.run_id] = active
        cancelled = reloaded.cancel_run("swe_active1")
        assert cancelled.status == "failed"
        assert cancelled.error == "Cancelled by user."

    def test_real_git_fix_changed_files_and_merge_to_fork(self, manager, tmp_path):
        upstream, fork = _setup_repo_and_fork(tmp_path)

        def mock_get(url, headers=None, timeout=10.0, **kwargs):
            resp = Mock()
            if url.endswith("/user"):
                resp.status_code = 200
                resp.headers = {"X-OAuth-Scopes": "repo"}
                resp.json.return_value = {"login": "vaasu2906", "name": "Vasu", "avatar_url": "", "html_url": ""}
                return resp
            if "/issues/12" in url:
                resp.status_code = 200
                resp.json.return_value = {
                    "number": 12,
                    "state": "open",
                    "title": "Fix greet function in app.py",
                    "body": "greet should say hello instead of hi",
                    "assignees": [],
                }
                return resp
            resp.status_code = 200
            resp.json.return_value = {"default_branch": "main"}
            return resp

        def mock_post(url, headers=None, json=None, timeout=15.0, **kwargs):
            resp = Mock()
            if url.endswith("/pulls"):
                resp.status_code = 201
                resp.json.return_value = {"number": 88, "html_url": "https://github.com/org/demo/pull/88", "title": json["title"]}
                return resp
            if url.endswith("/merges"):
                resp.status_code = 201
                resp.text = '{"sha": "deadbeef123456"}'
                resp.json.return_value = {"sha": "deadbeef123456", "html_url": "https://github.com/vaasu2906/demo/commit/deadbeef123456"}
                return resp
            resp.status_code = 201
            resp.json.return_value = {"full_name": "vaasu2906/demo", "clone_url": str(fork)}
            return resp

        # Mock coder LLM returning whitespace-offset search block -> flexible matcher still applies cleanly!
        mock_gw = Mock()
        mock_gw.generate.return_value = Mock(
            text='{"target_file": "app.py", "reasoning": "Return hello instead of hi.", "edits": [{"file": "app.py", "search": "    return \'hi \' + name", "replace": "    return \'hello \' + name"}]}'
        )

        with patch("requests.get", side_effect=mock_get), patch("requests.post", side_effect=mock_post):
            run = manager.start_resolution(
                issue_url="https://github.com/org/demo/issues/12",
                github_token="ghp_test_token_1234567890",
                auto_pr=True,
                require_approval=False,
                clone_url_override=str(upstream),
                fork_url_override=str(fork),
                gateway=mock_gw,
            )
            assert run.status == "completed"
            assert run.commit_sha
            assert len(run.changed_files) >= 1
            app_entry = manager.get_changed_file(run.run_id, "app.py")
            assert "return 'hello ' + name" in app_entry["content"]

            merged = manager.merge_to_fork(run.run_id, github_token="ghp_test_token_1234567890")
            assert merged.is_merged is True
            assert merged.merge_commit_sha == "deadbeef123456"

    def test_swe_agent_excludes_hermes_even_when_global_provider_is_hermes(self, manager, tmp_path, monkeypatch):
        from src.llm.providers import LLMSettingsStore
        import src.agents.specialized.swe_agent as swe_mod

        store = LLMSettingsStore(store_path=tmp_path / "llm.json")
        store.update({"active_provider": "hermes", "hermes_model": "hermes3:8b", "model": ""})
        monkeypatch.setattr(swe_mod, "llm_settings_store", store)
        monkeypatch.setattr("src.llm.gateway.llm_settings_store", store)

        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")

        called_models = []
        mock_resp = Mock()
        mock_resp.raise_for_status = Mock()
        mock_resp.json.return_value = {
            "choices": [{
                "message": {
                    "content": '{"target_file": "app.py", "reasoning": "fix", "edits": [{"file": "app.py", "search": "return \'hi\'", "replace": "return \'hello\'"}]}'
                }
            }]
        }

        def fake_post(url, json=None, **kwargs):
            called_models.append(json["model"])
            return mock_resp

        with patch("requests.post", side_effect=fake_post):
            res = manager._llm_synthesize_fix(
                ws_path=ws,
                issue_title="greet should return hello",
                issue_body="",
                contributing_text="",
                failure_output="",
                gateway=None,
            )

        assert res["target_file"] == "app.py"
        assert called_models
        assert all("hermes" not in m.lower() for m in called_models)

    def test_build_pr_body_honors_oppia_style_pr_template(self, tmp_path):
        from src.agents.specialized.swe_agent import SweRun

        ws = tmp_path / "repo"
        tpl = ws / ".github" / "PULL_REQUEST_TEMPLATE.md"
        tpl.parent.mkdir(parents=True)
        tpl.write_text(
            "## Overview\n1. This PR fixes #[fill_in_number_here].\n## Essential Checklist\n- [ ] Item\n## Proof that changes are correct\n",
            encoding="utf-8",
        )
        run = SweRun(
            run_id="swe_prtpl",
            issue_url="https://github.com/oppia/oppia/issues/28413",
            owner="oppia",
            repo="oppia",
            issue_number=28413,
            issue_title="Acceptance CI failure",
            reasoning="Fixed spec assertion",
            changed_files=[{"path": "spec.ts"}],
        )
        body = SweAgentManager._build_pr_body(ws, run)
        assert "## Overview" in body
        assert "1. This PR fixes #28413." in body
        assert "## Essential Checklist" in body
        assert "## Proof that changes are correct" in body
        assert "[fill_in_number_here]" not in body

    def test_llm_synthesize_discovers_go_source_files_over_unrelated_json(self, manager, tmp_path):
        ws = tmp_path / "go_repo"
        (ws / "scripts").mkdir(parents=True)
        (ws / "router").mkdir(parents=True)
        (ws / "scripts" / "batch-with-identify.json").write_text('{"batch": []}\n', encoding="utf-8")
        (ws / "router" / "cors.go").write_text("package router\nfunc corsMiddleware() {}\n", encoding="utf-8")

        mock_gw = Mock()
        mock_gw.generate.return_value = Mock(
            text='{"target_file": "router/cors.go", "reasoning": "restrict cors", "edits": [{"file": "router/cors.go", "search": "func corsMiddleware() {}", "replace": "func corsMiddleware() { /* strict */ }"}]}'
        )
        res = manager._llm_synthesize_fix(
            ws_path=ws,
            issue_title="Permissive CORS configuration on server",
            issue_body="Check CORS origins",
            contributing_text="",
            failure_output="",
            gateway=mock_gw,
        )
        assert res["target_file"] == "router/cors.go"
        assert "strict" in (ws / "router" / "cors.go").read_text(encoding="utf-8")

    def test_content_grep_ranks_cors_handler_above_unrelated_batch_test_file(self, manager, tmp_path):
        ws = tmp_path / "rudder_like"
        (ws / "router" / "batchrouter").mkdir(parents=True)
        (ws / "gateway").mkdir(parents=True)
        (ws / "router" / "batchrouter" / "eloqua_test.go").write_text(
            "package eloqua\nfunc TestBatch() {}\n", encoding="utf-8"
        )
        (ws / "gateway" / "handle_lifecycle.go").write_text(
            'package gateway\n// handles /v1/batch\nfunc setup() {\n\tc := cors.New(cors.Options{AllowCredentials: true})\n\t_ = c\n}\n',
            encoding="utf-8",
        )

        captured_user_prompt = []
        mock_gw = Mock()

        def fake_gen(role=None, system=None, user=None, max_tokens=None):
            captured_user_prompt.append(user or "")
            return Mock(
                text='{"target_file": "gateway/handle_lifecycle.go", "reasoning": "cors", "edits": [{"file": "gateway/handle_lifecycle.go", "search": "AllowCredentials: true", "replace": "AllowCredentials: false"}]}'
            )

        mock_gw.generate.side_effect = fake_gen
        res = manager._llm_synthesize_fix(
            ws_path=ws,
            issue_title="Permissive CORS configuration on /v1/batch",
            issue_body="The /v1/batch endpoint enables cors AllowCredentials true for arbitrary origins.",
            contributing_text="",
            failure_output="",
            gateway=mock_gw,
        )
        assert res["target_file"] == "gateway/handle_lifecycle.go"
        assert "gateway/handle_lifecycle.go" in captured_user_prompt[0]

    def test_validate_patched_content_rejects_unbalanced_go_and_placeholder_domains(self):
        orig = "func setup() {\n\tc := cors.New(cors.Options{\n\t\tAllowCredentials: true,\n\t})\n}\n"
        # Broken single-line replacement leaving unbalanced braces/parens
        broken = "func setup() {\n\tc := cors.New(cors.Options{AllowCredentials: false}\n\t\tAllowCredentials: true,\n\t})\n}\n"
        with pytest.raises(RuntimeError, match="unbalanced (parentheses|braces)"):
            SweAgentManager._validate_patched_content("gateway/handle_lifecycle.go", orig, broken, "")

        # Hardcoded placeholder domain
        placeholder = 'func setup() {\n\tc := cors.New(cors.Options{AllowedOrigins: []string{"https://trusted-origin.com"}})\n}\n'
        with pytest.raises(RuntimeError, match="trusted-origin.com"):
            SweAgentManager._validate_patched_content("gateway/handle_lifecycle.go", orig, placeholder, "")

        # Clean balanced replacement passes
        clean = "func setup() {\n\tc := cors.New(cors.Options{\n\t\tAllowCredentials: false,\n\t})\n}\n"
        SweAgentManager._validate_patched_content("gateway/handle_lifecycle.go", orig, clean, "")

        # Chained call corruption like ])([ is rejected even when paren counts stay balanced
        ts_orig = "await expectRow([\n  null,\n]);\n"
        ts_bad = "await expectRow([\n  null\n])([\n  null,\n]);\n"
        with pytest.raises(RuntimeError, match="invalid syntax sequence"):
            SweAgentManager._validate_patched_content("spec.ts", ts_orig, ts_bad, "")

    def test_frontend_ts_issue_does_not_match_unrelated_python_tests(self, tmp_path):
        ws = tmp_path / "oppia_like"
        ws.mkdir()
        (ws / ".git").mkdir()
        jobs_dir = ws / "core" / "jobs"
        jobs_dir.mkdir(parents=True)
        (jobs_dir / "exploration_sync_test.py").write_text("import filetype\ndef test_x(): pass\n", encoding="utf-8")
        (ws / "tests").mkdir()
        for i in range(45):
            (ws / "tests" / f"test_x_{i}.py").write_text("def test_ok(): pass\n", encoding="utf-8")

        cmd, _ = SweAgentManager._detect_test_command(
            ws,
            "",
            issue_title="[BUG]: Exploration completion rate pie chart never renders",
            issue_body="pie-chart.component.ts fails in Angular stats tab.",
        )
        assert cmd is None
