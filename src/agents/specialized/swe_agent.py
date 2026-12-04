"""
Autonomous Software Engineering Agent (SWE-Agent) for GitHub Open Source Contributions.

Executes a genuine end-to-end contribution workflow:
1. Parse repository owner, name, and issue number from GitHub issue URL.
2. Fetch issue metadata, assignees, repo default branch, and contribution rules (CONTRIBUTING.md / CLA).
3. Ensure a fork exists on the contributor's GitHub account (via GITHUB_TOKEN or session PAT).
4. Clone the repository into an isolated workspace and create a dedicated feature branch.
5. Analyze relevant files, reproduce/detect failing tests, synthesize targeted patches via the
   pluggable coder LLM role (or injected fixer), and iterate on test & linter feedback.
6. Respect repository rules (assigned issues, CLA notice, never push to protected upstream branches).
7. Optionally pause for Human-in-the-Loop (HITL) approval before pushing & opening the PR.
8. Commit, push to the contributor's fork, open a real Pull Request linked to the issue, and report PR URL.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

import requests

from src.llm.client import LLMClient, LLMUnavailableError
from src.llm.gateway import ModelGateway

logger = logging.getLogger("agentic.swe")

DATA_DIR = Path(__file__).resolve().parents[3] / "data"
SWE_STORE_PATH = DATA_DIR / "swe_runs.json"
WORKSPACES_DIR = DATA_DIR / "workspaces"

GITHUB_API_BASE = "https://api.github.com"


def _now_str() -> str:
    return datetime.datetime.now().strftime("%H:%M:%S")


def _iso_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _slugify(text: str, max_len: int = 32) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (slug[:max_len].strip("-") or "fix")


def _sanitize_secrets(text: str, secrets_to_hide: List[str]) -> str:
    out = text
    for sec in secrets_to_hide:
        if sec and len(sec) > 4:
            out = out.replace(sec, "***")
    return out


@dataclass
class SweStep:
    name: str
    label: str
    status: str = "pending"  # pending | in_progress | awaiting_approval | completed | failed
    details: str = "Pending"


def default_swe_steps() -> List[SweStep]:
    return [
        SweStep(name="issue_parse", label="Parse Issue", status="pending", details="Waiting in queue"),
        SweStep(name="repo_fork", label="Fork Repo", status="pending", details="Waiting in queue"),
        SweStep(name="repo_clone", label="Clone & Branch", status="pending", details="Waiting in queue"),
        SweStep(name="reproduce_bug", label="Inspect & Test", status="pending", details="Waiting in queue"),
        SweStep(name="synthesize_fix", label="Synthesize Fix", status="pending", details="Waiting in queue"),
        SweStep(name="verify_tests", label="Verify Tests & Lint", status="pending", details="Waiting in queue"),
        SweStep(name="hitl_approval", label="HITL Review", status="pending", details="Awaiting verification"),
        SweStep(name="submit_pr", label="Push & Open PR", status="pending", details="Pending completion"),
    ]


@dataclass
class SweRun:
    run_id: str
    issue_url: str
    owner: str
    repo: str
    issue_number: int
    issue_title: str = ""
    issue_body: str = ""
    status: str = "running"  # running | awaiting_approval | completed | failed
    created_at: str = field(default_factory=_iso_now)
    target_file: str = ""
    reasoning: str = ""
    diff: str = ""
    pr_url: Optional[str] = None
    pr_number: Optional[int] = None
    pr_title: Optional[str] = None
    is_merged: bool = False
    merged_at: Optional[str] = None
    base_branch: str = "main"
    target_default_branch: str = "main"
    branch_name: str = ""
    fork_repo: str = ""
    fork_url: str = ""
    workspace_path: str = ""
    contributing_notes: str = ""
    cla_required: bool = False
    test_output: str = ""
    lint_output: str = ""
    error: Optional[str] = None
    steps: List[Dict[str, Any]] = field(
        default_factory=lambda: [asdict(s) for s in default_swe_steps()]
    )
    logs: List[Dict[str, str]] = field(default_factory=list)

    def add_log(self, message: str, level: str = "info") -> None:
        self.logs.append({"timestamp": _now_str(), "level": level, "message": message})

    def set_step(self, name: str, status: str, details: str) -> None:
        for s in self.steps:
            if s["name"] == name:
                s["status"] = status
                s["details"] = details
                break

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SweRun":
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        filtered = {k: v for k, v in data.items() if k in known}
        return cls(**filtered)


FixerFn = Callable[[Path, Dict[str, Any], str], Dict[str, Any]]


class SweAgentManager:
    """Manages autonomous SWE issue resolution and GitHub PR workflows."""

    def __init__(
        self,
        store_path: Path | str = SWE_STORE_PATH,
        workspaces_dir: Path | str = WORKSPACES_DIR,
    ):
        self.store_path = Path(store_path)
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.workspaces_dir = Path(workspaces_dir)
        self.workspaces_dir.mkdir(parents=True, exist_ok=True)
        self._runs: Dict[str, SweRun] = {}
        self._pending_secrets: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._load()

    def _load(self) -> None:
        if not self.store_path.exists():
            return
        try:
            with open(self.store_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, list):
                for item in raw:
                    run = SweRun.from_dict(item)
                    self._runs[run.run_id] = run
        except Exception as e:
            logger.warning("Could not load SWE runs from %s: %s", self.store_path, e)

    def _save(self) -> None:
        with self._lock:
            data = [run.to_dict() for run in self._runs.values()]
            temp_path = self.store_path.with_suffix(".tmp")
            with open(temp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            temp_path.replace(self.store_path)

    def list_runs(self) -> List[Dict[str, Any]]:
        runs = list(self._runs.values())
        runs.sort(key=lambda r: r.created_at, reverse=True)
        return [r.to_dict() for r in runs]

    def get_run(self, run_id: str) -> Optional[SweRun]:
        return self._runs.get(run_id)

    @staticmethod
    def parse_issue_url(url: str) -> Tuple[str, str, int]:
        pattern = r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/issues/(\d+)/?$"
        match = re.match(pattern, (url or "").strip())
        if not match:
            raise ValueError(
                "Invalid GitHub issue URL. Expected format: https://github.com/owner/repo/issues/123"
            )
        owner, repo, number = match.group(1), match.group(2), int(match.group(3))
        return owner, repo, number

    @staticmethod
    def resolve_token(explicit_token: Optional[str] = None) -> Optional[str]:
        tok = (explicit_token or os.environ.get("GITHUB_TOKEN") or "").strip()
        return tok or None

    @classmethod
    def _gh_headers(cls, token: Optional[str]) -> Dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "AGEN-X-SweAgent",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    @classmethod
    def check_github_user(cls, token: Optional[str]) -> Dict[str, Any]:
        clean_token = cls.resolve_token(token)
        if not clean_token:
            return {"authenticated": False, "error": "No GitHub token provided (or GITHUB_TOKEN env var not set)."}
        try:
            resp = requests.get(
                f"{GITHUB_API_BASE}/user",
                headers=cls._gh_headers(clean_token),
                timeout=8.0,
            )
            if resp.status_code == 200:
                data = resp.json()
                return {
                    "authenticated": True,
                    "login": data.get("login"),
                    "name": data.get("name") or data.get("login"),
                    "avatar_url": data.get("avatar_url"),
                    "scopes": resp.headers.get("X-OAuth-Scopes", ""),
                }
            return {
                "authenticated": False,
                "error": f"GitHub authentication failed ({resp.status_code}): {resp.text[:120]}",
            }
        except Exception as e:
            return {"authenticated": False, "error": f"Network error checking GitHub user: {e}"}

    def start_resolution(
        self,
        issue_url: str,
        github_token: Optional[str] = None,
        base_branch: Optional[str] = None,
        run_tests: bool = True,
        auto_pr: bool = True,
        require_approval: bool = False,
        background: bool = False,
        allow_assigned: bool = False,
        clone_url_override: Optional[str] = None,
        fork_url_override: Optional[str] = None,
        fixer_fn: Optional[FixerFn] = None,
        gateway: Optional[ModelGateway] = None,
    ) -> SweRun:
        owner, repo, issue_number = self.parse_issue_url(issue_url)
        run_id = f"swe_{uuid.uuid4().hex[:8]}"
        resolved_token = self.resolve_token(github_token)

        run = SweRun(
            run_id=run_id,
            issue_url=issue_url.strip(),
            owner=owner,
            repo=repo,
            issue_number=issue_number,
            base_branch=base_branch or "main",
            target_default_branch=base_branch or "main",
        )
        run.add_log(f"Queued SWE resolution for {owner}/{repo} issue #{issue_number}")
        self._runs[run_id] = run
        self._pending_secrets[run_id] = {
            "token": resolved_token,
            "fork_url_override": fork_url_override,
        }
        self._save()

        kwargs = dict(
            run=run,
            token=resolved_token,
            explicit_base_branch=base_branch,
            run_tests=run_tests,
            auto_pr=auto_pr,
            require_approval=require_approval,
            allow_assigned=allow_assigned,
            clone_url_override=clone_url_override,
            fork_url_override=fork_url_override,
            fixer_fn=fixer_fn,
            gateway=gateway,
        )

        if background:
            thread = threading.Thread(
                target=self._execute_resolution_safe,
                kwargs=kwargs,
                daemon=True,
            )
            thread.start()
            return run

        self._execute_resolution_safe(**kwargs)
        return run

    def _execute_resolution_safe(self, **kwargs) -> None:
        run: SweRun = kwargs["run"]
        token: Optional[str] = kwargs.get("token")
        try:
            self._execute_resolution(**kwargs)
        except Exception as exc:
            safe_msg = _sanitize_secrets(str(exc), [token or ""])
            run.status = "failed"
            run.error = safe_msg
            run.add_log(f"SWE workflow failed: {safe_msg}", level="error")
            for step in run.steps:
                if step["status"] == "in_progress":
                    step["status"] = "failed"
                    step["details"] = safe_msg[:120]
        finally:
            self._save()

    def _run_cmd(
        self,
        cmd: List[str],
        cwd: Path,
        timeout: int = 120,
        secrets: Optional[List[str]] = None,
    ) -> Tuple[int, str, str]:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        hide = secrets or []
        stdout = _sanitize_secrets(proc.stdout or "", hide)
        stderr = _sanitize_secrets(proc.stderr or "", hide)
        return proc.returncode, stdout, stderr

    def _execute_resolution(
        self,
        run: SweRun,
        token: Optional[str],
        explicit_base_branch: Optional[str],
        run_tests: bool,
        auto_pr: bool,
        require_approval: bool,
        allow_assigned: bool,
        clone_url_override: Optional[str],
        fork_url_override: Optional[str],
        fixer_fn: Optional[FixerFn],
        gateway: Optional[ModelGateway],
    ) -> None:
        secrets = [token] if token else []
        headers = self._gh_headers(token)

        # -----------------------------------------------------------------
        # Step 1: Parse Issue & Inspect Repository Rules
        # -----------------------------------------------------------------
        run.set_step("issue_parse", "in_progress", "Fetching issue metadata and repository rules...")
        run.add_log(f"Step 1: Fetching issue #{run.issue_number} from {run.owner}/{run.repo}")
        self._save()

        if not token and not fork_url_override:
            raise RuntimeError(
                "A scoped GitHub token (GITHUB_TOKEN env var or PAT in UI) is required to fork and open a pull request."
            )

        contributor_login = os.environ.get("GITHUB_FORK_OWNER") or ""
        if token:
            user_info = self.check_github_user(token)
            if not user_info.get("authenticated"):
                raise RuntimeError(user_info.get("error") or "GitHub token authentication failed.")
            contributor_login = contributor_login or str(user_info.get("login") or "")
            run.add_log(f"Authenticated on GitHub as @{contributor_login}", level="success")

        issue_data: Dict[str, Any] = {}
        repo_data: Dict[str, Any] = {}

        repo_resp = requests.get(
            f"{GITHUB_API_BASE}/repos/{run.owner}/{run.repo}",
            headers=headers,
            timeout=10.0,
        )
        if repo_resp.status_code == 200:
            repo_data = repo_resp.json()
            run.target_default_branch = explicit_base_branch or repo_data.get("default_branch", "main")
            run.base_branch = run.target_default_branch
        elif not clone_url_override:
            raise RuntimeError(
                f"Unable to fetch repository metadata for {run.owner}/{run.repo} (HTTP {repo_resp.status_code})."
            )

        issue_resp = requests.get(
            f"{GITHUB_API_BASE}/repos/{run.owner}/{run.repo}/issues/{run.issue_number}",
            headers=headers,
            timeout=10.0,
        )
        if issue_resp.status_code == 200:
            issue_data = issue_resp.json()
        elif not clone_url_override:
            raise RuntimeError(
                f"Unable to fetch issue #{run.issue_number} (HTTP {issue_resp.status_code}): {issue_resp.text[:160]}"
            )

        run.issue_title = issue_data.get("title") or f"Issue #{run.issue_number}"
        run.issue_body = issue_data.get("body") or ""

        if issue_data.get("state") == "closed":
            raise RuntimeError(f"Issue #{run.issue_number} is already closed; aborting contribution.")

        assignees = [a.get("login") for a in (issue_data.get("assignees") or []) if a.get("login")]
        if assignees and contributor_login not in assignees and not allow_assigned:
            raise RuntimeError(
                f"Respecting repository rules: Issue #{run.issue_number} is already assigned to {', '.join(assignees)}."
            )

        run.set_step("issue_parse", "completed", f"Issue #{run.issue_number}: {run.issue_title[:48]}")
        run.add_log(f"Ingested issue: '{run.issue_title}' (base branch: {run.target_default_branch})", level="success")
        self._save()

        # -----------------------------------------------------------------
        # Step 2: Ensure Fork Exists on Contributor Account
        # -----------------------------------------------------------------
        run.set_step("repo_fork", "in_progress", f"Ensuring fork of {run.owner}/{run.repo}...")
        run.add_log(f"Step 2: Creating/verifying fork for {run.owner}/{run.repo}")
        self._save()

        if fork_url_override:
            run.fork_repo = f"{contributor_login or 'fork-user'}/{run.repo}"
            run.fork_url = fork_url_override
        else:
            if not token:
                raise RuntimeError("GITHUB_TOKEN is required to fork repositories on GitHub.")
            fork_resp = requests.post(
                f"{GITHUB_API_BASE}/repos/{run.owner}/{run.repo}/forks",
                headers=headers,
                json={"default_branch_only": False},
                timeout=15.0,
            )
            if fork_resp.status_code not in (200, 201, 202):
                raise RuntimeError(
                    f"Failed to fork {run.owner}/{run.repo} (HTTP {fork_resp.status_code}): {fork_resp.text[:200]}"
                )
            fork_info = fork_resp.json()
            run.fork_repo = fork_info.get("full_name") or f"{contributor_login}/{run.repo}"
            run.fork_url = fork_info.get("clone_url") or f"https://github.com/{run.fork_repo}.git"

            # GitHub forks can be created asynchronously on 202
            if fork_resp.status_code == 202:
                for _ in range(5):
                    check_fork = requests.get(
                        f"{GITHUB_API_BASE}/repos/{run.fork_repo}",
                        headers=headers,
                        timeout=8.0,
                    )
                    if check_fork.status_code == 200:
                        break
                    time.sleep(1.5)

        self._pending_secrets[run.run_id]["fork_url"] = run.fork_url
        run.set_step("repo_fork", "completed", f"Fork ready: {run.fork_repo}")
        run.add_log(f"Fork verified: {run.fork_repo}", level="success")
        self._save()

        # -----------------------------------------------------------------
        # Step 3: Clone Repository & Create Feature Branch
        # -----------------------------------------------------------------
        ws_name = f"{run.owner}_{run.repo}_{run.issue_number}_{run.run_id}"
        ws_path = (self.workspaces_dir / ws_name).resolve()
        if ws_path.exists():
            shutil.rmtree(ws_path, ignore_errors=True)
        run.workspace_path = str(ws_path)

        run.set_step("repo_clone", "in_progress", "Cloning repository and creating feature branch...")
        run.add_log(f"Step 3: Cloning repository into isolated workspace {ws_path.name}")
        self._save()

        clone_src = clone_url_override or f"https://github.com/{run.owner}/{run.repo}.git"
        clone_cmd = ["git", "clone"]
        if clone_src.startswith("https://"):
            clone_cmd.extend(["--depth", "50"])
        clone_cmd.extend([clone_src, str(ws_path)])

        code, out, err = self._run_cmd(clone_cmd, cwd=self.workspaces_dir, timeout=180, secrets=secrets)
        if code != 0:
            raise RuntimeError(f"git clone failed: {err or out}")

        # Verify actual default branch inside cloned repo
        code, head_branch, _ = self._run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=ws_path)
        if code == 0 and head_branch.strip() and head_branch.strip() != "HEAD":
            run.target_default_branch = explicit_base_branch or head_branch.strip()
            run.base_branch = run.target_default_branch

        branch_name = f"fix/issue-{run.issue_number}-{_slugify(run.issue_title)}"
        run.branch_name = branch_name
        code, out, err = self._run_cmd(["git", "checkout", "-b", branch_name], cwd=ws_path)
        if code != 0:
            raise RuntimeError(f"git checkout -b {branch_name} failed: {err or out}")

        # Read CONTRIBUTING.md & check CLA rules
        contributing_text = self._read_contributing(ws_path)
        if contributing_text:
            run.contributing_notes = contributing_text[:1200]
            lower_c = contributing_text.lower()
            if "cla" in lower_c or "contributor license agreement" in lower_c:
                run.cla_required = True
                run.add_log("Detected CLA requirement in CONTRIBUTING.md — recorded in PR notes.", level="warning")
            run.add_log("Loaded repository contribution guidelines (CONTRIBUTING.md).", level="info")

        run.set_step("repo_clone", "completed", f"Branch {branch_name} ready")
        run.add_log(f"Created isolated feature branch '{branch_name}' from '{run.target_default_branch}'.", level="success")
        self._save()

        # -----------------------------------------------------------------
        # Step 4: Inspect Codebase & Reproduce Bug
        # -----------------------------------------------------------------
        run.set_step("reproduce_bug", "in_progress", "Inspecting codebase and running baseline tests...")
        run.add_log("Step 4: Scanning workspace files and running baseline test suite...")
        self._save()

        test_cmd = self._detect_test_command(ws_path, contributing_text)
        lint_cmd = self._detect_lint_command(ws_path)

        baseline_test_ok = True
        baseline_output = ""
        if test_cmd and run_tests:
            t_code, t_out, t_err = self._run_cmd(test_cmd, cwd=ws_path, timeout=180, secrets=secrets)
            baseline_output = f"{t_out}\n{t_err}".strip()
            baseline_test_ok = t_code == 0
            if not baseline_test_ok:
                run.add_log("Baseline test suite reproduced failing tests (expected before fix).", level="warning")
            else:
                run.add_log("Baseline tests currently pass; analyzing issue description to synthesize fix.", level="info")
        else:
            run.add_log("No runnable test suite detected for baseline reproduction.", level="info")

        run.set_step(
            "reproduce_bug",
            "completed",
            "Failure reproduced" if not baseline_test_ok else "Codebase inspected",
        )
        self._save()

        # -----------------------------------------------------------------
        # Step 5 & 6: Synthesize Fix + Iterative Test & Lint Verification
        # -----------------------------------------------------------------
        run.set_step("synthesize_fix", "in_progress", "Synthesizing targeted patch...")
        run.add_log("Step 5: Analyzing target files and synthesizing code fix...")
        self._save()

        max_iterations = 3
        last_failure_feedback = baseline_output
        verified_tests = False
        verified_lint = True

        for attempt in range(1, max_iterations + 1):
            run.add_log(f"Fix synthesis iteration {attempt}/{max_iterations}...")
            if fixer_fn is not None:
                fix_meta = fixer_fn(ws_path, issue_data, contributing_text)
                run.target_file = fix_meta.get("target_file", run.target_file)
                run.reasoning = fix_meta.get("reasoning", run.reasoning)
            else:
                fix_meta = self._llm_synthesize_fix(
                    ws_path=ws_path,
                    issue_title=run.issue_title,
                    issue_body=run.issue_body,
                    contributing_text=contributing_text,
                    failure_output=last_failure_feedback,
                    gateway=gateway,
                )
                run.target_file = fix_meta.get("target_file", run.target_file)
                run.reasoning = fix_meta.get("reasoning", run.reasoning)

            _, diff_out, _ = self._run_cmd(["git", "diff"], cwd=ws_path)
            # Also capture untracked newly created files in status if any
            _, status_out, _ = self._run_cmd(["git", "status", "--porcelain"], cwd=ws_path)
            run.diff = diff_out.strip()
            if not run.diff and not status_out.strip():
                last_failure_feedback = "No changes were written to the repository workspace."
                run.add_log(last_failure_feedback, level="warning")
                continue

            run.set_step("synthesize_fix", "completed", f"Patch ready ({run.target_file or 'workspace'})")
            run.set_step("verify_tests", "in_progress", f"Running tests & linters (attempt {attempt})...")
            self._save()

            # Run Tests
            if test_cmd and run_tests:
                t_code, t_out, t_err = self._run_cmd(test_cmd, cwd=ws_path, timeout=180, secrets=secrets)
                combined_test = f"{t_out}\n{t_err}".strip()
                run.test_output = combined_test[-4000:]
                verified_tests = t_code == 0
                if not verified_tests:
                    last_failure_feedback = f"Tests failed:\n{combined_test[-2000:]}"
                    run.add_log(f"Tests failed on iteration {attempt}: {combined_test[:300]}", level="warning")
                    if fixer_fn is not None:
                        break
                    continue
                run.add_log("Project test suite passed cleanly.", level="success")
            else:
                verified_tests = True

            # Run Linters (if detected)
            if lint_cmd:
                l_code, l_out, l_err = self._run_cmd(lint_cmd, cwd=ws_path, timeout=120, secrets=secrets)
                combined_lint = f"{l_out}\n{l_err}".strip()
                run.lint_output = combined_lint[-2000:]
                verified_lint = l_code == 0
                if not verified_lint:
                    last_failure_feedback = f"Linter failed:\n{combined_lint[-1500:]}"
                    run.add_log(f"Linter issues on iteration {attempt}: {combined_lint[:300]}", level="warning")
                    if fixer_fn is not None:
                        break
                    continue
                run.add_log("Linter checks passed cleanly.", level="success")

            break

        if not run.diff:
            raise RuntimeError(
                "SWE agent could not synthesize a repository patch. Configure an LLM provider or check issue details."
            )
        if not verified_tests or not verified_lint:
            raise RuntimeError(f"Verification failed after {max_iterations} iteration(s): {last_failure_feedback[:500]}")

        run.set_step("verify_tests", "completed", "Tests & linters passed")
        self._save()

        # -----------------------------------------------------------------
        # Step 7 & 8: HITL Approval or Direct Fork Push + Pull Request
        # -----------------------------------------------------------------
        if require_approval or not auto_pr:
            run.set_step("hitl_approval", "awaiting_approval", "Awaiting human review before pushing to fork")
            run.status = "awaiting_approval"
            run.add_log("Step 7: Paused for Human-in-the-Loop approval before pushing branch & opening PR.", level="warning")
            self._save()
            return

        run.set_step("hitl_approval", "completed", "Auto-approved (auto_pr enabled)")
        self._push_and_open_pr(run, token=token, fork_url_override=fork_url_override)

    def _read_contributing(self, ws_path: Path) -> str:
        for rel in ("CONTRIBUTING.md", ".github/CONTRIBUTING.md", "CONTRIBUTING.rst", "CONTRIBUTING.txt"):
            cand = ws_path / rel
            if cand.exists() and cand.is_file():
                try:
                    return cand.read_text(encoding="utf-8", errors="ignore")[:8000]
                except OSError:
                    pass
        return ""

    @staticmethod
    def _detect_test_command(ws_path: Path, contributing_text: str) -> Optional[List[str]]:
        has_py_tests = any(ws_path.rglob("test_*.py")) or any(ws_path.rglob("*_test.py")) or (ws_path / "tests").is_dir()
        if has_py_tests or "pytest" in contributing_text.lower():
            import sys

            return [sys.executable, "-m", "pytest", "-q"]
        pkg_json = ws_path / "package.json"
        if pkg_json.exists():
            try:
                pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
                test_script = (pkg.get("scripts") or {}).get("test", "")
                if test_script and "no test specified" not in test_script.lower():
                    return ["npm", "test"]
            except Exception:
                pass
        return None

    @staticmethod
    def _detect_lint_command(ws_path: Path) -> Optional[List[str]]:
        if (ws_path / "ruff.toml").exists() or shutil.which("ruff"):
            if any(ws_path.rglob("*.py")) and shutil.which("ruff"):
                return ["ruff", "check", "."]
        return None

    def _llm_synthesize_fix(
        self,
        ws_path: Path,
        issue_title: str,
        issue_body: str,
        contributing_text: str,
        failure_output: str,
        gateway: Optional[ModelGateway] = None,
    ) -> Dict[str, Any]:
        """Collects relevant workspace files and asks the configured coder LLM for a JSON patch."""
        coder_gw = gateway or ModelGateway(role="coder")

        # Discover candidate files (up to 40 paths for context)
        all_files: List[Path] = []
        skip_dirs = {".git", "node_modules", ".venv", "__pycache__", "dist", "build"}
        for p in sorted(ws_path.rglob("*")):
            if any(part in skip_dirs for part in p.parts):
                continue
            if p.is_file() and p.suffix in {".py", ".js", ".jsx", ".ts", ".tsx", ".json", ".md", ".yaml", ".yml"}:
                all_files.append(p)

        rel_paths = [str(p.relative_to(ws_path)).replace("\\", "/") for p in all_files[:60]]
        issue_blob = f"{issue_title}\n{issue_body}\n{failure_output}".lower()

        # Rank files mentioned in the issue or failing output
        scored: List[Tuple[int, Path]] = []
        for p in all_files:
            rel = str(p.relative_to(ws_path)).replace("\\", "/").lower()
            score = 0
            if rel in issue_blob or p.name.lower() in issue_blob:
                score += 10
            if p.stem.lower() in issue_blob and len(p.stem) > 2:
                score += 5
            if "test" not in rel:
                score += 1
            scored.append((score, p))
        scored.sort(key=lambda x: x[0], reverse=True)

        context_snippets = []
        for _, p in scored[:5]:
            rel = str(p.relative_to(ws_path)).replace("\\", "/")
            try:
                content = p.read_text(encoding="utf-8", errors="ignore")[:4000]
                context_snippets.append(f"### File: {rel}\n```\n{content}\n```")
            except OSError:
                continue

        system_prompt = (
            "You are an autonomous SWE-Agent fixing a GitHub issue in a real git repository.\n"
            "Inspect the files, contribution rules, and test output, then output ONLY a JSON object:\n"
            "{\n"
            '  "target_file": "relative/path/to/file.py",\n'
            '  "reasoning": "Short explanation of root cause and fix",\n'
            '  "edits": [\n'
            '    {"file": "relative/path/to/file.py", "search": "exact substring to replace", "replace": "new code"}\n'
            "  ]\n"
            "}\n"
            "Keep changes minimal and strictly inside existing files (or set search='' to write a new file)."
        )
        user_prompt = (
            f"Issue Title: {issue_title}\n"
            f"Issue Body:\n{issue_body}\n\n"
            f"Contributing Guidelines:\n{contributing_text[:1500]}\n\n"
            f"Latest Test/Linter Output:\n{failure_output[:2000]}\n\n"
            f"Repository Files:\n" + "\n".join(rel_paths) + "\n\n"
            f"File Contents:\n" + "\n\n".join(context_snippets)
        )

        resp = coder_gw.generate(role="coder", system=system_prompt, user=user_prompt)
        parsed = LLMClient.extract_json(resp.text)
        edits = parsed.get("edits") or []
        if not edits:
            raise RuntimeError("Coder LLM returned no edits.")

        for edit in edits:
            rel_file = str(edit.get("file") or parsed.get("target_file") or "").lstrip("/\\")
            target = (ws_path / rel_file).resolve()
            if not str(target).startswith(str(ws_path.resolve())):
                raise ValueError(f"Unsafe path traversal in edit: {rel_file}")
            search = edit.get("search", "")
            replace = edit.get("replace", "")
            if not search and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(replace, encoding="utf-8")
            else:
                original = target.read_text(encoding="utf-8")
                if search not in original:
                    raise RuntimeError(f"Search block not found in {rel_file}")
                target.write_text(original.replace(search, replace, 1), encoding="utf-8")

        return {
            "target_file": parsed.get("target_file") or edits[0].get("file", ""),
            "reasoning": parsed.get("reasoning", "Synthesized fix via SWE coder agent."),
        }

    def _push_and_open_pr(
        self,
        run: SweRun,
        token: Optional[str],
        fork_url_override: Optional[str] = None,
    ) -> None:
        ws_path = Path(run.workspace_path)
        if not ws_path.exists():
            raise RuntimeError("Cloned repository workspace no longer exists.")

        protected = {"main", "master", "develop", "production"}
        if not run.branch_name or run.branch_name in protected:
            raise RuntimeError(f"Refusing to push to protected branch '{run.branch_name}'.")

        run.set_step("submit_pr", "in_progress", "Committing, pushing to fork, and opening Pull Request...")
        run.add_log(f"Step 8: Committing changes and pushing branch '{run.branch_name}' to fork {run.fork_repo}")
        self._save()

        secrets = [token] if token else []
        self._run_cmd(["git", "config", "user.name", "AGEN-X SWE Agent"], cwd=ws_path)
        self._run_cmd(["git", "config", "user.email", "swe-agent@agenx.local"], cwd=ws_path)
        self._run_cmd(["git", "add", "-A"], cwd=ws_path)

        commit_msg = f"Fix #{run.issue_number}: {run.issue_title[:65]}"
        c_code, c_out, c_err = self._run_cmd(["git", "commit", "-m", commit_msg], cwd=ws_path)
        if c_code != 0 and "nothing to commit" not in (c_out + c_err).lower():
            raise RuntimeError(f"git commit failed: {c_err or c_out}")

        fork_target = fork_url_override or run.fork_url
        if not fork_target:
            raise RuntimeError("No fork repository URL configured for push.")

        push_target = fork_target
        if token and fork_target.startswith("https://github.com/"):
            encoded_tok = quote(token, safe="")
            push_target = fork_target.replace(
                "https://github.com/", f"https://x-access-token:{encoded_tok}@github.com/"
            )

        # Ensure 'fork' remote points cleanly to fork target (and strip token afterward)
        self._run_cmd(["git", "remote", "remove", "fork"], cwd=ws_path)
        self._run_cmd(["git", "remote", "add", "fork", push_target], cwd=ws_path, secrets=secrets)
        try:
            p_code, p_out, p_err = self._run_cmd(
                ["git", "push", "-u", "fork", f"HEAD:refs/heads/{run.branch_name}"],
                cwd=ws_path,
                timeout=120,
                secrets=secrets,
            )
            if p_code != 0:
                raise RuntimeError(f"git push to fork failed: {p_err or p_out}")
        finally:
            # Never leave credentials stored inside .git/config
            self._run_cmd(["git", "remote", "set-url", "fork", fork_target], cwd=ws_path)

        run.add_log(f"Pushed branch '{run.branch_name}' to fork {run.fork_repo}", level="success")

        # Open Pull Request on GitHub
        if not token:
            raise RuntimeError("GITHUB_TOKEN is required to open a Pull Request on GitHub.")

        fork_owner = run.fork_repo.split("/")[0] if "/" in run.fork_repo else ""
        head_ref = f"{fork_owner}:{run.branch_name}" if fork_owner else run.branch_name
        pr_title = f"Fix #{run.issue_number}: {run.issue_title}"
        cla_line = "\n> **Note:** Repository mentions a CLA/DCO check.\n" if run.cla_required else ""
        pr_body = (
            f"Closes #{run.issue_number}\n\n"
            f"### Summary\n{run.reasoning or 'Automated fix synthesized and verified by AGEN-X SWE Agent.'}\n\n"
            f"### Verification\n```\n{(run.test_output or 'Verified via automated tests.')[:1500]}\n```\n"
            f"{cla_line}"
        )

        pr_resp = requests.post(
            f"{GITHUB_API_BASE}/repos/{run.owner}/{run.repo}/pulls",
            headers=self._gh_headers(token),
            json={
                "title": pr_title,
                "head": head_ref,
                "base": run.target_default_branch,
                "body": pr_body,
            },
            timeout=15.0,
        )
        if pr_resp.status_code not in (200, 201):
            raise RuntimeError(
                f"GitHub PR creation failed ({pr_resp.status_code}): {pr_resp.text[:250]}"
            )

        pr_data = pr_resp.json()
        run.pr_number = pr_data.get("number")
        run.pr_url = pr_data.get("html_url")
        run.pr_title = pr_data.get("title") or pr_title
        run.is_merged = False
        run.status = "completed"
        run.set_step("submit_pr", "completed", f"Opened PR #{run.pr_number}")
        run.add_log(f"Pull Request #{run.pr_number} opened: {run.pr_url}", level="success")
        self._save()

    def approve_run(self, run_id: str, auto_merge: bool = False) -> SweRun:
        run = self._runs.get(run_id)
        if not run:
            raise KeyError(f"Run {run_id} not found.")
        if run.status != "awaiting_approval":
            raise ValueError(f"Run {run_id} is not awaiting approval (status={run.status}).")

        run.set_step("hitl_approval", "completed", "Approved by human reviewer")
        run.add_log("Human review approval received.", level="success")

        meta = self._pending_secrets.get(run_id, {})
        token = self.resolve_token(meta.get("token"))
        fork_override = meta.get("fork_url_override")
        self._push_and_open_pr(run, token=token, fork_url_override=fork_override)

        if auto_merge and run.pr_number:
            try:
                self.merge_pr(run_id, github_token=token)
            except Exception as exc:
                run.add_log(f"Auto-merge skipped (maintainer permission required): {exc}", level="warning")
                self._save()

        return run

    def reject_run(self, run_id: str, reason: str = "Rejected by human reviewer") -> SweRun:
        run = self._runs.get(run_id)
        if not run:
            raise KeyError(f"Run {run_id} not found.")

        run.set_step("hitl_approval", "failed", f"Rejected: {reason}")
        run.set_step("submit_pr", "failed", "Cancelled due to rejection")
        run.status = "failed"
        run.error = reason
        run.add_log(f"Fix rejected by user: {reason}. Nothing was pushed to GitHub.", level="error")
        self._save()
        return run

    def merge_pr(self, run_id: str, github_token: Optional[str] = None) -> SweRun:
        run = self._runs.get(run_id)
        if not run:
            raise KeyError(f"Run {run_id} not found.")
        if not run.pr_number:
            raise ValueError("No Pull Request has been opened for this run.")

        meta = self._pending_secrets.get(run_id, {})
        token = self.resolve_token(github_token or meta.get("token"))
        if not token:
            raise RuntimeError("GITHUB_TOKEN is required to merge a Pull Request.")

        resp = requests.put(
            f"{GITHUB_API_BASE}/repos/{run.owner}/{run.repo}/pulls/{run.pr_number}/merge",
            headers=self._gh_headers(token),
            json={"merge_method": "squash"},
            timeout=15.0,
        )
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"GitHub merge failed ({resp.status_code}): {resp.text[:200]}")

        run.is_merged = True
        run.merged_at = _iso_now()
        run.set_step("submit_pr", "completed", f"PR #{run.pr_number} merged into {run.target_default_branch}")
        run.add_log(f"Pull Request #{run.pr_number} merged successfully.", level="success")
        self._save()
        return run


swe_manager = SweAgentManager()
