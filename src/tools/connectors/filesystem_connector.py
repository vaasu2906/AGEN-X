"""
Sandboxed Filesystem Connector, registered under tool name "filesystem".

Strictly confines all file reads, writes, edits, directory listings,
search, and deletions inside a configurable sandbox root (`workspace` arg
or AGENTIC_SANDBOX_ROOT). Rejects path traversal attempts with SandboxViolationError.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Dict, List

from src.governance.approval_gate import SandboxViolationError
from src.tools.base_tool import BaseTool, ToolSchema

DATA_DIR = Path(__file__).resolve().parents[3] / "data"
DEFAULT_SANDBOX_ROOT = DATA_DIR / "sandboxes"


class FilesystemConnector(BaseTool):
    name = "filesystem"
    schema = ToolSchema(
        input_fields=["operation", "path", "content", "search", "replace", "pattern", "workspace"],
        output_fields=["confirmation", "content", "entries", "matches", "path"],
    )

    def __init__(self, sandbox_root: Path | str | None = None):
        env_root = os.environ.get("AGENTIC_SANDBOX_ROOT")
        self.default_root = Path(sandbox_root or env_root or DEFAULT_SANDBOX_ROOT).resolve()
        self.default_root.mkdir(parents=True, exist_ok=True)

    def _resolve_root(self, workspace: str | None) -> Path:
        base = self.default_root
        if workspace:
            candidate = Path(workspace)
            if not candidate.is_absolute():
                candidate = (base / candidate).resolve()
            else:
                candidate = candidate.resolve()
            # Ensure custom relative workspace stays under default_root unless explicitly testing tmpdir
            if not str(candidate).startswith(str(base)) and not workspace.startswith(str(base)):
                # Only allow absolute workspace if it matches explicit sandbox_root
                if Path(workspace).resolve() != base:
                    raise SandboxViolationError(f"Workspace path escapes sandbox root: {workspace}")
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
        return base

    def _safe_path(self, root: Path, rel_path: str) -> Path:
        raw = (rel_path or ".").strip()
        if raw.startswith("/") or raw.startswith("\\") or re.match(r"^[A-Za-z]:", raw):
            target = Path(raw).resolve()
        else:
            target = (root / raw).resolve()

        try:
            target.relative_to(root.resolve())
        except ValueError as exc:
            raise SandboxViolationError(
                f"Access denied: path '{rel_path}' escapes sandbox '{root}'."
            ) from exc
        return target

    def run(self, args: Dict[str, Any]) -> Dict[str, Any]:
        op = str(args.get("operation") or "list_dir").strip().lower()
        root = self._resolve_root(args.get("workspace"))
        rel_path = str(args.get("path") or ".")
        target = self._safe_path(root, rel_path)

        if op == "read_file":
            if not target.is_file():
                raise FileNotFoundError(f"File not found: {rel_path}")
            text = target.read_text(encoding="utf-8", errors="replace")
            start_line = args.get("start_line")
            end_line = args.get("end_line")
            if start_line or end_line:
                lines = text.splitlines()
                s = max(1, int(start_line or 1)) - 1
                e = int(end_line) if end_line else len(lines)
                text = "\n".join(lines[s:e])
            return {
                "path": str(target.relative_to(root)).replace("\\", "/"),
                "content": text,
                "confirmation": f"Read {len(text)} char(s) from {rel_path}.",
            }

        if op == "write_file":
            content = str(args.get("content") or "")
            overwrite = bool(args.get("overwrite", True))
            if target.exists() and not overwrite:
                raise FileExistsError(f"File already exists and overwrite=False: {rel_path}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            return {
                "path": str(target.relative_to(root)).replace("\\", "/"),
                "confirmation": f"Wrote {len(content)} char(s) to {rel_path}.",
            }

        if op == "edit_file":
            if not target.is_file():
                raise FileNotFoundError(f"File not found: {rel_path}")
            search = str(args.get("search") or "")
            replace = str(args.get("replace") or "")
            if not search:
                raise ValueError("edit_file requires a non-empty 'search' block.")
            original = target.read_text(encoding="utf-8")
            if search not in original:
                raise ValueError(f"Search block not found in {rel_path}.")
            updated = original.replace(search, replace, 1)
            target.write_text(updated, encoding="utf-8")
            return {
                "path": str(target.relative_to(root)).replace("\\", "/"),
                "confirmation": f"Edited {rel_path} successfully.",
            }

        if op in ("delete", "delete_file"):
            if target == root:
                raise SandboxViolationError("Cannot delete sandbox root directory.")
            if not target.exists():
                raise FileNotFoundError(f"Path not found: {rel_path}")
            if target.is_file():
                target.unlink()
            else:
                import shutil

                shutil.rmtree(target)
            return {
                "path": rel_path,
                "confirmation": f"Deleted {rel_path}.",
            }

        if op == "list_dir":
            if not target.exists():
                return {"path": rel_path, "entries": [], "confirmation": "Directory does not exist yet."}
            entries: List[Dict[str, Any]] = []
            for p in sorted(target.rglob("*")):
                if any(part in {".git", "__pycache__", "node_modules", ".venv"} for part in p.parts):
                    continue
                rel = str(p.relative_to(root)).replace("\\", "/")
                entries.append(
                    {
                        "path": rel,
                        "type": "dir" if p.is_dir() else "file",
                        "size": p.stat().st_size if p.is_file() else 0,
                    }
                )
                if len(entries) >= 200:
                    break
            return {
                "path": rel_path,
                "entries": entries,
                "confirmation": f"Listed {len(entries)} item(s) under {rel_path}.",
            }

        if op == "search_files":
            pattern = str(args.get("pattern") or "")
            if not pattern:
                raise ValueError("search_files requires a non-empty 'pattern'.")
            regex = re.compile(pattern, re.IGNORECASE)
            matches: List[Dict[str, Any]] = []
            for p in sorted(target.rglob("*")):
                if not p.is_file() or any(part in {".git", "__pycache__", "node_modules", ".venv"} for part in p.parts):
                    continue
                try:
                    lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
                except OSError:
                    continue
                for idx, line in enumerate(lines, start=1):
                    if regex.search(line):
                        matches.append(
                            {
                                "file": str(p.relative_to(root)).replace("\\", "/"),
                                "line": idx,
                                "text": line[:200],
                            }
                        )
                        if len(matches) >= 50:
                            break
                if len(matches) >= 50:
                    break
            return {
                "path": rel_path,
                "matches": matches,
                "confirmation": f"Found {len(matches)} match(es) for '{pattern}'.",
            }

        raise ValueError(f"Unsupported filesystem operation '{op}'.")
