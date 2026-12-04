"""
GitHub Connector, registered under tool name "github".

Allows the autonomous agent to inspect issues, repository files, branches,
create forks, and open pull requests using GITHUB_TOKEN from environment variables.
"""
from __future__ import annotations

import base64
import os
from typing import Any, Dict

import requests

from src.tools.base_tool import BaseTool, ToolSchema

GITHUB_API_BASE = "https://api.github.com"


class GitHubConnector(BaseTool):
    name = "github"
    schema = ToolSchema(
        input_fields=["action", "owner", "repo", "issue_number", "path", "title", "head", "base", "body"],
        output_fields=["data", "confirmation"],
    )

    @staticmethod
    def _headers(token: str | None = None) -> Dict[str, str]:
        tok = (token or os.environ.get("GITHUB_TOKEN") or "").strip()
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "AGEN-X-GitHubTool",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        return headers

    def run(self, args: Dict[str, Any]) -> Dict[str, Any]:
        action = str(args.get("action") or "get_issue").strip().lower()
        owner = str(args.get("owner") or "").strip()
        repo = str(args.get("repo") or "").strip()
        headers = self._headers(args.get("github_token"))

        if not owner or not repo:
            raise ValueError("github tool requires 'owner' and 'repo'.")

        if action == "get_issue":
            num = int(args.get("issue_number") or 0)
            if num <= 0:
                raise ValueError("get_issue requires a valid 'issue_number'.")
            resp = requests.get(
                f"{GITHUB_API_BASE}/repos/{owner}/{repo}/issues/{num}",
                headers=headers,
                timeout=10.0,
            )
            resp.raise_for_status()
            data = resp.json()
            return {"data": data, "confirmation": f"Fetched issue #{num} from {owner}/{repo}."}

        if action == "get_repo":
            resp = requests.get(
                f"{GITHUB_API_BASE}/repos/{owner}/{repo}",
                headers=headers,
                timeout=10.0,
            )
            resp.raise_for_status()
            return {"data": resp.json(), "confirmation": f"Fetched repository metadata for {owner}/{repo}."}

        if action == "read_file":
            path = str(args.get("path") or "").lstrip("/")
            if not path:
                raise ValueError("read_file requires 'path'.")
            resp = requests.get(
                f"{GITHUB_API_BASE}/repos/{owner}/{repo}/contents/{path}",
                headers=headers,
                timeout=10.0,
            )
            resp.raise_for_status()
            payload = resp.json()
            content = ""
            if isinstance(payload, dict) and payload.get("encoding") == "base64":
                content = base64.b64decode(payload["content"]).decode("utf-8", errors="replace")
            return {"data": {"path": path, "content": content}, "confirmation": f"Read {path} from {owner}/{repo}."}

        if action == "fork_repo":
            if "Authorization" not in headers:
                raise PermissionError("GITHUB_TOKEN is required to fork a repository.")
            resp = requests.post(
                f"{GITHUB_API_BASE}/repos/{owner}/{repo}/forks",
                headers=headers,
                json={"default_branch_only": False},
                timeout=15.0,
            )
            resp.raise_for_status()
            return {"data": resp.json(), "confirmation": f"Forked {owner}/{repo}."}

        if action == "create_pr":
            if "Authorization" not in headers:
                raise PermissionError("GITHUB_TOKEN is required to open a pull request.")
            resp = requests.post(
                f"{GITHUB_API_BASE}/repos/{owner}/{repo}/pulls",
                headers=headers,
                json={
                    "title": args.get("title") or "Automated fix",
                    "head": args.get("head"),
                    "base": args.get("base") or "main",
                    "body": args.get("body") or "",
                },
                timeout=15.0,
            )
            resp.raise_for_status()
            pr = resp.json()
            return {"data": pr, "confirmation": f"Opened PR #{pr.get('number')}: {pr.get('html_url')}"}

        raise ValueError(f"Unsupported github action '{action}'.")
