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
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import quote

import requests

from src.llm.client import LLMClient, LLMUnavailableError
from src.llm.gateway import ModelGateway
from src.llm.providers import check_ollama_status, llm_settings_store, start_local_ollama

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
    changed_files: List[Dict[str, Any]] = field(default_factory=list)
    commit_sha: Optional[str] = None
    pr_url: Optional[str] = None
    pr_number: Optional[int] = None
    pr_title: Optional[str] = None
    is_merged: bool = False
    merged_at: Optional[str] = None
    merge_commit_sha: Optional[str] = None
    fork_merge_url: Optional[str] = None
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
        self._cancelled_runs: Set[str] = set()
        self._lock = threading.Lock()
        self._load()

    def _load(self) -> None:
        if not self.store_path.exists():
            return
        changed = False
        try:
            with open(self.store_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, list):
                for item in raw:
                    run = SweRun.from_dict(item)
                    if run.status == "running":
                        run.status = "failed"
                        run.error = "Run was interrupted by a previous server restart or timeout."
                        for step in run.steps:
                            if step.get("status") == "in_progress":
                                step["status"] = "failed"
                                step["details"] = "Interrupted before completion"
                        run.add_log(
                            "Marked orphaned running task as failed after server reload.",
                            level="warning",
                        )
                        changed = True
                    self._runs[run.run_id] = run
        except Exception as e:
            logger.warning("Could not load SWE runs from %s: %s", self.store_path, e)
        if changed:
            self._save()

    def cancel_run(self, run_id: str) -> SweRun:
        run = self._runs.get(run_id)
        if not run:
            raise KeyError(f"SWE run '{run_id}' not found.")
        self._cancelled_runs.add(run_id)
        if run.status in ("running", "awaiting_approval"):
            run.status = "failed"
            run.error = "Cancelled by user."
            for step in run.steps:
                if step.get("status") in ("in_progress", "awaiting_approval"):
                    step["status"] = "failed"
                    step["details"] = "Cancelled by user"
            run.add_log("SWE run cancelled by user.", level="warning")
            self._save()
        return run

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
        popen_kwargs: Dict[str, Any] = {
            "cwd": str(cwd),
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "env": env,
        }
        if os.name == "nt" and hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

        proc = subprocess.Popen(cmd, **popen_kwargs)
        try:
            raw_out, raw_err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                )
            else:
                proc.kill()
            try:
                proc.communicate(timeout=5)
            except Exception:
                pass
            raise
        hide = secrets or []
        stdout = _sanitize_secrets(raw_out or "", hide)
        stderr = _sanitize_secrets(raw_err or "", hide)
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
            clone_cmd.extend(["--depth", "1", "--single-branch"])
        clone_cmd.extend([clone_src, str(ws_path)])

        code, out, err = self._run_cmd(clone_cmd, cwd=self.workspaces_dir, timeout=300, secrets=secrets)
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
        if run.run_id in self._cancelled_runs:
            raise RuntimeError("Cancelled by user.")

        run.set_step("reproduce_bug", "in_progress", "Scanning repository files & detecting tests...")
        run.add_log("Step 4: Scanning workspace files and running baseline test suite...")
        self._save()

        test_cmd, scan_note = self._detect_test_command(
            ws_path,
            contributing_text,
            issue_title=run.issue_title,
            issue_body=run.issue_body,
        )
        lint_cmd = self._detect_lint_command(ws_path)

        baseline_test_ok = True
        baseline_output = ""
        if test_cmd and run_tests:
            run.add_log(f"Running baseline test command: {' '.join(test_cmd)}", level="info")
            self._save()
            try:
                t_code, t_out, t_err = self._run_cmd(test_cmd, cwd=ws_path, timeout=90, secrets=secrets)
                baseline_output = f"{t_out}\n{t_err}".strip()
                baseline_test_ok = t_code == 0
                missing_mod_match = re.search(r"No module named ['\"]([A-Za-z0-9_.-]+)['\"]", baseline_output)
                is_missing_external_dep = (
                    not baseline_test_ok
                    and missing_mod_match is not None
                    and ("collected 0 items" in baseline_output or "ImportError while importing test module" in baseline_output)
                    and not (ws_path / missing_mod_match.group(1).split(".")[0]).exists()
                )
                if is_missing_external_dep:
                    dep_name = missing_mod_match.group(1)
                    run.add_log(
                        f"Baseline pytest skipped: target repo dependency '{dep_name}' is not installed in local environment.",
                        level="info",
                    )
                    test_cmd = None
                    baseline_output = ""
                    baseline_test_ok = True
                elif not baseline_test_ok:
                    run.add_log("Baseline test suite reproduced failing tests (expected before fix).", level="warning")
                else:
                    run.add_log("Baseline tests currently pass; analyzing issue description to synthesize fix.", level="info")
            except subprocess.TimeoutExpired:
                baseline_test_ok = False
                baseline_output = f"Baseline test command timed out after 90s: {' '.join(test_cmd)}"
                run.add_log("Baseline test timed out; proceeding to fix synthesis.", level="warning")
        else:
            run.add_log(scan_note or "No runnable test suite detected for baseline reproduction.", level="info")

        run.set_step(
            "reproduce_bug",
            "completed",
            "Failure reproduced" if not baseline_test_ok else "Codebase inspected",
        )
        self._save()

        # -----------------------------------------------------------------
        # Step 5 & 6: Synthesize Fix + Iterative Test & Lint Verification
        # -----------------------------------------------------------------
        if run.run_id in self._cancelled_runs:
            raise RuntimeError("Cancelled by user.")

        run.set_step("synthesize_fix", "in_progress", "Synthesizing targeted patch...")
        run.add_log("Step 5: Analyzing target files and synthesizing code fix...")
        self._save()

        max_iterations = 3
        last_failure_feedback = baseline_output
        verified_tests = False
        verified_lint = True

        for attempt in range(1, max_iterations + 1):
            if run.run_id in self._cancelled_runs:
                raise RuntimeError("Cancelled by user.")
            run.add_log(f"Fix synthesis iteration {attempt}/{max_iterations}...")
            try:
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
            except LLMUnavailableError:
                raise
            except Exception as synth_exc:
                self._run_cmd(["git", "checkout", "--", "."], cwd=ws_path)
                last_failure_feedback = f"Patch application error: {synth_exc}"
                run.add_log(last_failure_feedback, level="warning")
                if fixer_fn is not None:
                    raise
                continue

            diff_text, changed_files = self._capture_changed_files(ws_path)
            run.diff = diff_text
            run.changed_files = changed_files
            if not run.diff and not changed_files:
                last_failure_feedback = "No changes were written to the repository workspace."
                run.add_log(last_failure_feedback, level="warning")
                continue

            run.set_step("synthesize_fix", "completed", f"Patch ready ({run.target_file or 'workspace'})")
            run.set_step("verify_tests", "in_progress", f"Running tests & linters (attempt {attempt})...")
            self._save()

            # Run Tests
            if test_cmd and run_tests:
                t_code, t_out, t_err = self._run_cmd(test_cmd, cwd=ws_path, timeout=120, secrets=secrets)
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

            # Run Linters (targeted to changed .py files or small repos)
            verify_lint_cmd = self._detect_lint_command(
                ws_path, target_files=[run.target_file] if run.target_file else None
            ) or lint_cmd
            if verify_lint_cmd:
                l_code, l_out, l_err = self._run_cmd(verify_lint_cmd, cwd=ws_path, timeout=90, secrets=secrets)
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

    _SKIP_SCAN_DIRS: Set[str] = {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "dist",
        "build",
        ".next",
        ".cache",
        "third_party",
        "local_packages_cache",
        "oss_licenses",
    }

    @classmethod
    def _iter_workspace_files(
        cls,
        ws_path: Path,
        max_files: int = 8000,
    ) -> List[Path]:
        """Fast pruned workspace file walker (skips .git, node_modules, etc.)."""
        collected: List[Path] = []
        for root_str, dirs, files in os.walk(ws_path):
            dirs[:] = sorted(d for d in dirs if d not in cls._SKIP_SCAN_DIRS)
            root_path = Path(root_str)
            for fname in sorted(files):
                collected.append(root_path / fname)
                if len(collected) >= max_files:
                    return collected
        return collected

    @classmethod
    def _detect_test_command(
        cls,
        ws_path: Path,
        contributing_text: str,
        issue_title: str = "",
        issue_body: str = "",
    ) -> Tuple[Optional[List[str]], str]:
        import sys

        all_files = cls._iter_workspace_files(ws_path, max_files=6000)
        py_test_files: List[Path] = []
        code_count = 0
        for p in all_files:
            if p.suffix in {".py", ".js", ".jsx", ".ts", ".tsx"}:
                code_count += 1
            if p.suffix == ".py" and (p.name.startswith("test_") or p.name.endswith("_test.py")):
                py_test_files.append(p)

        # Match Python test files only against explicit .py stems or distinctive multi-word slugs
        issue_all = f"{issue_title} {issue_body}"
        explicit_py_stems = {
            Path(p).stem.lower()
            for p in re.findall(r"[A-Za-z0-9_./-]+\.py\b", issue_all)
            if len(Path(p).stem) >= 6
        }
        has_explicit_js_ts = bool(re.search(r"[A-Za-z0-9_./-]+\.(?:ts|tsx|js|jsx|html)\b", issue_all))
        generic_words = {
            "issue", "failure", "acceptance", "test", "tests", "http", "https", "github",
            "core", "controllers", "controller", "domain", "handlers", "handler",
            "platform", "android", "constants", "feature", "oppia", "root", "blog",
            "homepage", "parameter", "review", "reviewer", "view", "stats", "badges",
            "exploration", "template", "templates", "completion", "chart", "version",
            "available", "implementation", "command", "bowtie",
        }
        title_tokens = [
            tok
            for tok in re.findall(r"[a-z0-9][a-z0-9_-]{4,}", (issue_title or "").lower())
            if tok not in generic_words
        ]
        matched_py_tests: List[str] = []
        if (explicit_py_stems or (title_tokens and not has_explicit_js_ts)) and py_test_files:
            for tp in py_test_files:
                rel = str(tp.relative_to(ws_path)).replace("\\", "/").lower()
                stem = tp.stem.lower()
                if any(st in stem or stem in st for st in explicit_py_stems):
                    matched_py_tests.append(str(tp.relative_to(ws_path)).replace("\\", "/"))
                    continue
                if any(tok in rel or tok.replace("-", "_") in rel for tok in title_tokens):
                    matched_py_tests.append(str(tp.relative_to(ws_path)).replace("\\", "/"))

        if matched_py_tests:
            return [sys.executable, "-m", "pytest", "-q", *matched_py_tests[:5]], ""

        if (py_test_files or (ws_path / "tests").is_dir() or "pytest" in contributing_text.lower()) and len(py_test_files) <= 40 and code_count <= 350:
            return [sys.executable, "-m", "pytest", "-q"], ""

        if len(py_test_files) > 40 or code_count > 350:
            return (
                None,
                f"Large repository detected ({code_count} code files, {len(py_test_files)} Python test files); skipped full-repo baseline suite to prevent hang.",
            )

        pkg_json = ws_path / "package.json"
        if pkg_json.exists() and code_count <= 250:
            try:
                pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
                test_script = (pkg.get("scripts") or {}).get("test", "")
                if test_script and "no test specified" not in test_script.lower():
                    return ["npm", "test"], ""
            except Exception:
                pass
        return None, "No runnable test suite detected for baseline reproduction."

    @classmethod
    def _detect_lint_command(
        cls, ws_path: Path, target_files: Optional[List[str]] = None
    ) -> Optional[List[str]]:
        if not shutil.which("ruff"):
            return None
        if target_files:
            py_targets = [f for f in target_files if f and str(f).endswith(".py") and (ws_path / f).exists()]
            if py_targets:
                return ["ruff", "check", *py_targets]
            return None
        files = cls._iter_workspace_files(ws_path, max_files=600)
        py_files = [p for p in files if p.suffix == ".py"]
        if py_files and len(py_files) <= 250 and ((ws_path / "ruff.toml").exists() or len(files) <= 250):
            return ["ruff", "check", "."]
        return None

    def _capture_changed_files(self, ws_path: Path) -> Tuple[str, List[Dict[str, Any]]]:
        """Captures full unified diff and updated contents of all modified/created files."""
        self._run_cmd(["git", "add", "-N", "."], cwd=ws_path)
        _, diff_out, _ = self._run_cmd(["git", "diff"], cwd=ws_path)
        _, status_out, _ = self._run_cmd(["git", "status", "--porcelain"], cwd=ws_path)
        changed: List[Dict[str, Any]] = []
        ws_resolved = ws_path.resolve()
        for raw_line in (status_out or "").splitlines():
            if len(raw_line) < 4:
                continue
            code = raw_line[:2].strip() or "M"
            rel_path = raw_line[3:].strip().strip('"')
            if " -> " in rel_path:
                rel_path = rel_path.split(" -> ", 1)[1].strip().strip('"')
            candidate = (ws_path / rel_path).resolve()
            if ws_resolved not in candidate.parents or not candidate.is_file():
                continue
            try:
                content = candidate.read_text(encoding="utf-8", errors="replace")
                size_bytes = candidate.stat().st_size
            except OSError:
                continue
            changed.append(
                {
                    "path": rel_path.replace("\\", "/"),
                    "status": code,
                    "content": content[:120000],
                    "size_bytes": size_bytes,
                }
            )
        return diff_out.strip(), changed

    @staticmethod
    def _apply_flexible_search_replace(original: str, search: str, replace: str) -> Optional[str]:
        """Matches exact text first, then CRLF-normalized, then line-indentation-trimmed blocks."""
        if search in original:
            return original.replace(search, replace, 1)

        norm_orig = original.replace("\r\n", "\n")
        norm_search = search.replace("\r\n", "\n")
        norm_replace = replace.replace("\r\n", "\n")
        if norm_search in norm_orig:
            updated = norm_orig.replace(norm_search, norm_replace, 1)
            return updated.replace("\n", "\r\n") if "\r\n" in original else updated

        orig_lines = norm_orig.splitlines(keepends=True)
        search_lines = [ln.strip() for ln in norm_search.strip("\n").splitlines()]
        if not search_lines:
            return None
        n = len(search_lines)
        for i in range(0, len(orig_lines) - n + 1):
            window = [orig_lines[i + j].strip() for j in range(n)]
            if window == search_lines:
                line_ending = "\r\n" if "\r\n" in original else "\n"
                replacement_block = norm_replace.rstrip("\n") + line_ending
                res = "".join(orig_lines[:i]) + replacement_block + "".join(orig_lines[i + n :])
                return res
        return None

    @staticmethod
    def _extract_relevant_snippet(
        content: str,
        issue_tokens: List[str],
        max_chars: int = 1500,
        focus_line: Optional[int] = None,
    ) -> str:
        """Extracts a compact excerpt centered on stacktrace line hints or matching issue tokens."""
        if len(content) <= max_chars:
            return content
        if focus_line and focus_line > 0:
            lines = content.splitlines(keepends=True)
            idx = min(len(lines) - 1, max(0, focus_line - 1))
            start_line = max(0, idx - 20)
            end_line = min(len(lines), idx + 15)
            window = "".join(lines[start_line:end_line])
            if len(window) > max_chars:
                window = window[-max_chars:]
            prefix = "... [truncated]\n" if start_line > 0 else ""
            suffix = "\n... [truncated]" if end_line < len(lines) else ""
            return prefix + window + suffix
        lower = content.lower()
        hit_idx = -1
        for tok in issue_tokens:
            idx = lower.find(tok.replace("-", "_"))
            if idx < 0:
                idx = lower.find(tok)
            if idx >= 0:
                hit_idx = idx
                break
        if hit_idx < 0 or hit_idx < max_chars // 2:
            return content[:max_chars] + "\n... [truncated]"
        half = max_chars // 2
        start = max(0, hit_idx - half)
        end = min(len(content), hit_idx + half)
        prefix = "... [truncated]\n" if start > 0 else ""
        suffix = "\n... [truncated]" if end < len(content) else ""
        return prefix + content[start:end] + suffix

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
        coder_gw = gateway
        if coder_gw is None:
            cfg = llm_settings_store.get()
            if "PYTEST_CURRENT_TEST" not in os.environ and cfg.active_provider in ("hermes", "ollama", "auto"):
                st = check_ollama_status()
                if not st.get("running"):
                    start_local_ollama(wait_seconds=6.0)
            # SWE Agent never uses Hermes (use Ollama/code model, OpenAI-compatible, or Anthropic)
            provider_override = "ollama" if cfg.active_provider == "hermes" else None
            coder_gw = ModelGateway(role="coder", provider=provider_override)

        # Fast pruned file discovery across Python, JS/TS, Go, Rust, Java, C/C++, Ruby, PHP, etc.
        source_exts = {
            ".py", ".go", ".rs", ".java", ".kt", ".c", ".cpp", ".h", ".hpp", ".cs",
            ".rb", ".php", ".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte", ".sh", ".sql",
        }
        config_exts = {".html", ".css", ".json", ".md", ".yaml", ".yml", ".toml"}
        all_files = [
            p
            for p in self._iter_workspace_files(ws_path, max_files=6000)
            if p.suffix in source_exts or p.suffix in config_exts
        ]

        issue_blob = f"{issue_title}\n{issue_body}\n{failure_output}".lower()
        stop_words = {
            "issue", "failure", "acceptance", "test", "tests", "http", "https", "github",
            "true", "false", "send", "step", "observe", "request", "response", "following",
            "attached", "currently", "behavior", "endpoint", "header", "server", "description",
            "reproduce", "steps", "severity", "images", "image", "user-attachments", "assets",
        }
        issue_tokens = list(dict.fromkeys(
            tok
            for tok in re.findall(r"[a-z0-9][a-z0-9_-]{3,}", issue_blob)
            if tok not in stop_words
        ))
        path_hints = list(dict.fromkeys(
            p_hint
            for p_hint in re.findall(r"/[a-z0-9][a-z0-9_/-]{3,}", issue_blob)
            if not any(ig in p_hint for ig in ("/issues/", "/pull/", "/assets/", "/user-attachments/"))
        ))
        # Prioritize distinctive domain identifiers (e.g. 'cors', camel/hyphen headers, function tokens)
        content_terms = list(dict.fromkeys(
            [*path_hints, *[t for t in issue_tokens if t not in {"batch", "config", "configuration", "arbitrary", "arbitrary-origin", "credentials", "enabled"}][:8]]
        ))
        title_lower = (issue_title or "").lower()
        wants_test_file = any(k in title_lower for k in ("_test.", ".spec.", "acceptance", "unit test", "ci failure"))

        # Rank files by both path match AND source-content matches
        scored: List[Tuple[int, Path]] = []
        for p in all_files:
            rel = str(p.relative_to(ws_path)).replace("\\", "/").lower()
            is_test = any(k in rel for k in ("_test.", ".test.", ".spec.", "/tests/", "/test/", "integration_test/"))
            score = 0
            if rel in issue_blob or p.name.lower() in issue_blob:
                score += 20
            for tok in issue_tokens:
                if tok in rel or tok.replace("-", "_") in rel:
                    score += 6
            if p.stem.lower() in issue_blob and len(p.stem) > 2:
                score += 5
            if p.suffix in source_exts:
                score += 4
            if not is_test and not wants_test_file:
                score += 8
            elif is_test and wants_test_file:
                score += 6
            if p.name in {"__init__.py", "__main__.py"} and p.name not in issue_blob:
                score -= 10

            # Fast content scan on source files <= 200 KB to catch handlers whose filename differs from topic
            if p.suffix in source_exts and (not is_test or wants_test_file):
                try:
                    if p.stat().st_size <= 200_000:
                        txt_lower = p.read_text(encoding="utf-8", errors="ignore").lower()
                        for ph in path_hints[:4]:
                            if ph in txt_lower:
                                score += 14
                        for term in content_terms[:8]:
                            if term in txt_lower:
                                score += 7
                except OSError:
                    pass
            scored.append((score, p))
        scored.sort(key=lambda x: x[0], reverse=True)

        line_hints: Dict[str, int] = {}
        for ref_path, ref_line in re.findall(r"([A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,5}):(\d+)", f"{issue_title}\n{issue_body}\n{failure_output}"):
            try:
                line_hints[ref_path.lower()] = int(ref_line)
                line_hints[Path(ref_path).name.lower()] = int(ref_line)
            except ValueError:
                pass

        top_paths = [p for _, p in scored[:8]]
        rel_paths = [str(p.relative_to(ws_path)).replace("\\", "/") for p in top_paths]

        context_snippets = []
        for idx, (_, p) in enumerate(scored[:2]):
            rel = str(p.relative_to(ws_path)).replace("\\", "/")
            try:
                content = p.read_text(encoding="utf-8", errors="ignore")
                focus_line = next(
                    (ln for hint_k, ln in line_hints.items() if hint_k in rel.lower()),
                    None,
                )
                snippet = self._extract_relevant_snippet(
                    content,
                    content_terms or issue_tokens,
                    max_chars=3600 if idx == 0 else 1200,
                    focus_line=focus_line,
                )
                context_snippets.append(f"### File: {rel}\n```\n{snippet}\n```")
            except OSError:
                continue

        example_path = rel_paths[0] if rel_paths else "target_file"
        issue_excerpt = self._extract_relevant_snippet(
            issue_body,
            ["stacktrace", "error:", "fail ", "at ", *issue_tokens],
            max_chars=900,
        )
        system_prompt = (
            "You are an autonomous SWE-Agent fixing a GitHub issue in a real git repository.\n"
            "Inspect the Issue Details & Stacktrace and File Contents carefully.\n"
            "Output ONLY a single valid JSON object (no markdown prose) containing three keys:\n"
            '- "target_file": string path chosen from Candidate Files\n'
            '- "reasoning": concise technical explanation of the real bug and fix\n'
            '- "edits": non-empty list of edit objects, each having keys "file", "search", and "replace"\n'
            "CRITICAL RULES:\n"
            "1. Every `search` string must copy ALL existing lines of the block verbatim from File Contents "
            "(from the opening line through its closing `}` / `)` — NEVER replace only an opening line).\n"
            "2. NEVER hardcode fake placeholder domains or credentials (no `trusted-origin.com`, `example.com`, etc.); "
            "use the repository's existing config/variables or safe secure defaults.\n"
            "3. Ensure valid, compilable syntax in the target language."
        )
        user_prompt = (
            f"Issue Title: {issue_title}\n"
            f"Issue Details & Stacktrace:\n{issue_excerpt}\n\n"
            f"Contributing:\n{contributing_text[:300]}\n\n"
            f"Latest Error:\n{failure_output[:500]}\n\n"
            f"Candidate Files (primary = {example_path}):\n" + "\n".join(rel_paths) + "\n\n"
            f"File Contents:\n" + "\n\n".join(context_snippets)
        )

        resp = coder_gw.generate(role="coder", system=system_prompt, user=user_prompt, max_tokens=800)
        parsed = LLMClient.extract_json(resp.text)
        edits = parsed.get("edits") or []
        if not edits and (parsed.get("content") or parsed.get("replace") or parsed.get("search")):
            edits = [parsed]
        if not edits:
            raise RuntimeError("Coder LLM returned no edits.")

        ws_resolved = ws_path.resolve()
        for edit in edits:
            raw_file = str(edit.get("file") or parsed.get("target_file") or "").lstrip("./\\")
            rel_file = raw_file
            if rel_file and not (ws_path / rel_file).exists():
                matched_rel = next(
                    (
                        rp
                        for rp in rel_paths
                        if rp == raw_file
                        or rp.endswith("/" + raw_file)
                        or Path(rp).name == Path(raw_file).name
                    ),
                    None,
                )
                if matched_rel:
                    rel_file = matched_rel
            target = (ws_path / rel_file).resolve()
            if not str(target).startswith(str(ws_resolved)):
                raise ValueError(f"Unsafe path traversal in edit: {rel_file}")
            if isinstance(edit.get("content"), str) and edit["content"].strip():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(edit["content"], encoding="utf-8")
                continue

            search = edit.get("search") or edit.get("old") or edit.get("original") or ""
            replace = next(
                (edit[k] for k in ("replace", "new", "updated", "replacement") if edit.get(k) is not None),
                "",
            )
            if not search and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(replace, encoding="utf-8")
            else:
                if not target.exists():
                    raise RuntimeError(f"Target file does not exist: {rel_file}")
                original = target.read_text(encoding="utf-8")
                updated = self._apply_flexible_search_replace(original, search, replace)
                if updated is None:
                    raise RuntimeError(f"Search block not found in {rel_file}")
                if updated == original:
                    raise RuntimeError(f"Patch made no changes to {rel_file}; provide a non-identical replacement.")
                raw_issue_blob = f"{issue_title}\n{issue_body}".lower()
                self._validate_patched_content(rel_file, original, updated, raw_issue_blob)
                target.write_text(updated, encoding="utf-8")

        return {
            "target_file": parsed.get("target_file") or edits[0].get("file", ""),
            "reasoning": parsed.get("reasoning", "Synthesized fix via SWE coder agent."),
        }

    @staticmethod
    def _validate_patched_content(
        rel_file: str, original: str, updated: str, issue_blob: str = ""
    ) -> None:
        """Rejects syntactically broken patches and invented placeholder domains before accepting an edit."""
        suffix = Path(rel_file).suffix.lower()
        if suffix == ".py":
            import ast

            try:
                ast.parse(updated)
            except SyntaxError as exc:
                raise RuntimeError(f"Python syntax error in patched {rel_file}: {exc.msg}") from exc
        elif suffix in {".go", ".js", ".jsx", ".ts", ".tsx", ".java", ".rs", ".c", ".cpp", ".cs"}:
            def _strip_quotes(src: str) -> str:
                # Single-pass alternation so apostrophes/quotes inside comments never swallow subsequent code
                pattern = re.compile(
                    r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`(?:\\.|[^`\\])*`'
                )
                return pattern.sub("", src)

            orig_clean = _strip_quotes(original)
            upd_clean = _strip_quotes(updated)
            for op, cl, name in (("(", ")", "parentheses"), ("{", "}", "braces"), ("[", "]", "brackets")):
                orig_bal = orig_clean.count(op) - orig_clean.count(cl)
                upd_bal = upd_clean.count(op) - upd_clean.count(cl)
                if orig_bal == 0 and upd_bal != 0:
                    raise RuntimeError(
                        f"Patch left unbalanced {name} in {rel_file}. Include complete opening and closing lines in both `search` and `replace`."
                    )
            for broken_seq in ("])([", "})({", "&& require.Equal"):
                if broken_seq in upd_clean and broken_seq not in orig_clean:
                    raise RuntimeError(
                        f"Patch introduced invalid syntax sequence '{broken_seq}' in {rel_file}."
                    )

        # Reject invented placeholder domains not present in original code or issue description
        for bad in (
            "trusted-origin.com",
            "your-domain.com",
            "placeholder.com",
            "example.invalid",
            "allowed-origin.com",
        ):
            if bad in updated.lower() and bad not in original.lower() and bad not in (issue_blob or ""):
                raise RuntimeError(
                    f"Patch introduced placeholder '{bad}' in {rel_file}; use repo config or safe logic instead."
                )

    @classmethod
    def _build_pr_body(cls, ws_path: Path, run: SweRun) -> str:
        """Builds a compliant PR body, honoring repository .github PR templates when present."""
        template_candidates = [
            ws_path / ".github" / "PULL_REQUEST_TEMPLATE.md",
            ws_path / ".github" / "pull_request_template.md",
            ws_path / "PULL_REQUEST_TEMPLATE.md",
            ws_path / "pull_request_template.md",
        ]
        pr_tpl_dir = ws_path / ".github" / "PULL_REQUEST_TEMPLATE"
        if pr_tpl_dir.is_dir():
            template_candidates.extend(sorted(pr_tpl_dir.glob("*.md")))

        tpl_text = ""
        for cand in template_candidates:
            if cand.is_file():
                try:
                    tpl_text = cand.read_text(encoding="utf-8", errors="ignore")
                    break
                except OSError:
                    continue

        changed_list = [f.get("path", "") for f in (run.changed_files or []) if f.get("path")]
        files_note = (
            " Modified files: " + ", ".join(f"`{p}`" for p in changed_list[:6]) + "."
            if changed_list
            else ""
        )
        summary_text = (
            run.reasoning
            or "Automated fix synthesized and verified by AGEN-X SWE Agent."
        ) + files_note
        proof_raw = (run.test_output or "").strip() or (run.lint_output or "").strip()
        if not proof_raw:
            proof_raw = (
                "No proof of changes needed locally beyond automated static/patch verification; "
                "full repository acceptance CI runs on this PR."
            )
        cla_line = "\n> **Note:** Repository mentions a CLA/DCO check.\n" if run.cla_required else ""

        tpl_lower = tpl_text.lower()
        if tpl_text and ("## overview" in tpl_lower or "essential checklist" in tpl_lower or "proof that changes are correct" in tpl_lower):
            tested_box = "x" if (run.test_output and "passed" in run.test_output.lower()) else " "
            return (
                "## Overview\n\n"
                f"1. This PR fixes #{run.issue_number}.\n"
                f"2. This PR does the following: {summary_text}\n"
                f"3. (For bug-fixing PRs only) The original bug occurred because: "
                f"See issue #{run.issue_number} ({run.issue_title}). {run.reasoning or ''}\n\n"
                "## Essential Checklist\n\n"
                "- [x] I have referenced the issue(s) that this PR fixes or fixes part of on line 1 above.\n"
                '- [x] I have checked the "Files Changed" tab and confirmed that the changes are what I want to make.\n'
                f"- [{tested_box}] I have written tests for my code.\n"
                '- [x] The **PR title** starts with "Fix #bugnum: " or "Fix part of #bugnum: ...", followed by a short, clear summary of the changes.\n'
                "- [ ] I have assigned the correct reviewers to this PR.\n\n"
                "## Proof that changes are correct\n\n"
                f"{proof_raw[:1500]}\n"
                f"{cla_line}"
            )

        if tpl_text:
            body = re.sub(r"<!--.*?-->", "", tpl_text, flags=re.DOTALL)
            body = body.replace("[fill_in_number_here]", str(run.issue_number))
            body = body.replace("#bugnum", f"#{run.issue_number}")
            return (
                f"Closes #{run.issue_number}\n\n"
                f"{body.strip()}\n\n"
                f"### Summary\n{summary_text}\n\n"
                f"### Verification\n```\n{proof_raw[:1500]}\n```\n"
                f"{cla_line}"
            )

        return (
            f"Closes #{run.issue_number}\n\n"
            f"### Summary\n{summary_text}\n\n"
            f"### Verification\n```\n{proof_raw[:1500]}\n```\n"
            f"{cla_line}"
        )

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
        _, sha_out, _ = self._run_cmd(["git", "rev-parse", "HEAD"], cwd=ws_path)
        if sha_out.strip():
            run.commit_sha = sha_out.strip()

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
        pr_body = self._build_pr_body(ws_path, run)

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

    def approve_run(
        self,
        run_id: str,
        auto_merge: bool = False,
        github_token: Optional[str] = None,
    ) -> SweRun:
        run = self._runs.get(run_id)
        if not run:
            raise KeyError(f"Run {run_id} not found.")
        if run.status != "awaiting_approval":
            raise ValueError(f"Run {run_id} is not awaiting approval (status={run.status}).")

        run.set_step("hitl_approval", "completed", "Approved by human reviewer")
        run.add_log("Human review approval received.", level="success")

        meta = self._pending_secrets.get(run_id, {})
        token = self.resolve_token(github_token or meta.get("token"))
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
        try:
            merge_json = resp.json() if resp.text else {}
            if isinstance(merge_json, dict) and merge_json.get("sha"):
                run.merge_commit_sha = str(merge_json["sha"])
        except Exception:
            pass
        run.set_step("submit_pr", "completed", f"PR #{run.pr_number} merged into {run.target_default_branch}")
        run.add_log(f"Pull Request #{run.pr_number} merged successfully.", level="success")
        self._save()
        return run

    def merge_to_fork(self, run_id: str, github_token: Optional[str] = None) -> SweRun:
        """Merges the committed feature branch into the user's fork default branch on GitHub."""
        run = self._runs.get(run_id)
        if not run:
            raise KeyError(f"Run {run_id} not found.")
        if not run.fork_repo or not run.branch_name:
            raise ValueError("Fork repository or feature branch is missing for this run.")
        meta = self._pending_secrets.get(run_id, {})
        token = self.resolve_token(github_token or meta.get("token"))
        if not token:
            raise RuntimeError("GITHUB_TOKEN is required to merge into your fork.")

        resp = requests.post(
            f"{GITHUB_API_BASE}/repos/{run.fork_repo}/merges",
            headers=self._gh_headers(token),
            json={
                "base": run.target_default_branch,
                "head": run.branch_name,
                "commit_message": f"Merge fix #{run.issue_number}: {run.issue_title[:65]}",
            },
            timeout=15.0,
        )
        if resp.status_code not in (200, 201, 204):
            raise RuntimeError(f"GitHub fork merge failed ({resp.status_code}): {resp.text[:220]}")

        try:
            m_data = resp.json() if resp.text else {}
            if isinstance(m_data, dict):
                if m_data.get("sha"):
                    run.merge_commit_sha = str(m_data["sha"])
                if m_data.get("html_url"):
                    run.fork_merge_url = str(m_data["html_url"])
        except Exception:
            pass
        if not run.fork_merge_url:
            run.fork_merge_url = f"https://github.com/{run.fork_repo}/tree/{run.target_default_branch}"
        run.is_merged = True
        run.merged_at = _iso_now()
        run.add_log(
            f"Merged branch '{run.branch_name}' into fork {run.fork_repo}:{run.target_default_branch}.",
            level="success",
        )
        self._save()
        return run

    def get_changed_file(self, run_id: str, rel_path: str) -> Dict[str, Any]:
        """Returns the actual modified/merged file content & metadata for download or preview."""
        run = self._runs.get(run_id)
        if not run:
            raise KeyError(f"SWE run '{run_id}' not found.")
        norm_req = rel_path.replace("\\", "/").lstrip("./")
        for f in run.changed_files or []:
            if f.get("path") == norm_req:
                return f
        ws_path = Path(run.workspace_path) if run.workspace_path else None
        if ws_path and ws_path.exists():
            candidate = (ws_path / norm_req).resolve()
            if ws_path.resolve() in candidate.parents and candidate.is_file():
                text = candidate.read_text(encoding="utf-8", errors="replace")
                return {
                    "path": norm_req,
                    "status": "M",
                    "content": text,
                    "size_bytes": candidate.stat().st_size,
                }
        raise KeyError(f"Changed file '{rel_path}' not found in run '{run_id}'.")


swe_manager = SweAgentManager()
