"""
Full Project Scaffolder — generates complete, runnable, tested software projects
from natural-language descriptions inside a sandboxed workspace directory.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List


@dataclass
class ProjectSpec:
    project_slug: str
    title: str
    entity_singular: str
    entity_plural: str
    with_auth: bool
    is_cli: bool
    extra_fields: List[str]


def infer_project_spec(prompt: str) -> ProjectSpec:
    p = prompt.lower()
    with_auth = any(k in p for k in ("auth", "login", "signup", "user", "jwt", "session"))
    is_cli = "cli" in p or "command line" in p or "command-line" in p

    entity_map = [
        ("todo", ("todo", "todos", "Todo App")),
        ("task", ("task", "tasks", "Task Manager")),
        ("note", ("note", "notes", "Notes App")),
        ("expense", ("expense", "expenses", "Expense Tracker")),
        ("bookmark", ("bookmark", "bookmarks", "Bookmark Manager")),
        ("blog", ("post", "posts", "Blog Platform")),
        ("contact", ("contact", "contacts", "Contacts App")),
        ("habit", ("habit", "habits", "Habit Tracker")),
        ("ticket", ("ticket", "tickets", "Issue Tracker")),
    ]
    singular, plural, title = "item", "items", "Workspace App"
    for kw, (s, pl, t) in entity_map:
        if kw in p:
            singular, plural, title = s, pl, t
            break

    extra_fields: List[str] = []
    if "priority" in p:
        extra_fields.append("priority")
    if "due" in p or "deadline" in p:
        extra_fields.append("due_date")
    if "amount" in p or "expense" in p or "price" in p:
        extra_fields.append("amount")
    if "tag" in p or "category" in p:
        extra_fields.append("category")

    slug_base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "generated-app"
    return ProjectSpec(
        project_slug=slug_base,
        title=title,
        entity_singular=singular,
        entity_plural=plural,
        with_auth=with_auth or True if ("app" in p or "api" in p) and "no auth" not in p else with_auth,
        is_cli=is_cli,
        extra_fields=extra_fields,
    )


def generate_project_files(prompt: str) -> tuple[ProjectSpec, Dict[str, str]]:
    """Returns (ProjectSpec, mapping of relative_path -> file_content)."""
    spec = infer_project_spec(prompt)
    if spec.is_cli:
        return spec, _build_cli_project(prompt, spec)
    return spec, _build_fastapi_project(prompt, spec)


def _build_cli_project(prompt: str, spec: ProjectSpec) -> Dict[str, str]:
    files: Dict[str, str] = {}
    files["requirements.txt"] = "pytest>=8.0.0\n"
    files[".env.example"] = "APP_ENV=development\nDATA_FILE=./data.json\n"
    files["app/__init__.py"] = ""
    files["app/cli.py"] = f'''"""Generated CLI tool for: {prompt}"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List


class Store:
    def __init__(self, path: Path | str = "data.json"):
        self.path = Path(path)

    def load(self) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        return json.loads(self.path.read_text(encoding="utf-8"))

    def save(self, items: List[Dict[str, Any]]) -> None:
        self.path.write_text(json.dumps(items, indent=2), encoding="utf-8")

    def add(self, title: str) -> Dict[str, Any]:
        items = self.load()
        entry = {{"id": len(items) + 1, "title": title, "completed": False}}
        items.append(entry)
        self.save(items)
        return entry

    def list_items(self) -> List[Dict[str, Any]]:
        return self.load()


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="{spec.title} CLI")
    parser.add_argument("--store", default="data.json")
    sub = parser.add_subparsers(dest="cmd", required=True)
    add_p = sub.add_parser("add")
    add_p.add_argument("title")
    sub.add_parser("list")
    args = parser.parse_args(argv)
    store = Store(args.store)
    if args.cmd == "add":
        print(json.dumps(store.add(args.title)))
    elif args.cmd == "list":
        print(json.dumps(store.list_items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''
    files["tests/__init__.py"] = ""
    files["tests/test_cli.py"] = '''from app.cli import Store, main


def test_store_add_and_list(tmp_path):
    db = tmp_path / "items.json"
    store = Store(db)
    created = store.add("Write documentation")
    assert created["id"] == 1
    assert created["title"] == "Write documentation"
    assert len(store.list_items()) == 1


def test_cli_exit_code(tmp_path, capsys):
    db = tmp_path / "items.json"
    assert main(["--store", str(db), "add", "First task"]) == 0
    assert main(["--store", str(db), "list"]) == 0
    out = capsys.readouterr().out
    assert "First task" in out
'''
    files["README.md"] = f"""# {spec.title} (CLI)

Generated from prompt: `{prompt}`

## Setup
```bash
pip install -r requirements.txt
```

## Run
```bash
python -m app.cli add "My first {spec.entity_singular}"
python -m app.cli list
```

## Run Tests
```bash
pytest -v
```
"""
    return files


def _build_fastapi_project(prompt: str, spec: ProjectSpec) -> Dict[str, str]:
    ent = spec.entity_singular
    ents = spec.entity_plural
    files: Dict[str, str] = {}

    files["requirements.txt"] = (
        "fastapi>=0.115.0\n"
        "uvicorn>=0.30.0\n"
        "pydantic>=2.9.0\n"
        "pytest>=8.0.0\n"
        "httpx>=0.27.0\n"
    )
    files[".env.example"] = (
        "APP_ENV=development\n"
        "DATABASE_PATH=./app.db\n"
        "AUTH_SECRET=replace-with-a-long-random-secret\n"
    )
    files["app/__init__.py"] = ""
    files["app/config.py"] = '''"""Application configuration loaded from environment variables."""
from __future__ import annotations

import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATABASE_PATH = Path(os.environ.get("DATABASE_PATH", str(BASE_DIR / "app.db")))
AUTH_SECRET = os.environ.get("AUTH_SECRET") or secrets.token_hex(32)
'''

    files["app/db.py"] = f'''"""SQLite database initialization and connection helpers."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from app.config import DATABASE_PATH


def get_connection(db_path: Path | str | None = None) -> sqlite3.Connection:
    target = Path(db_path or DATABASE_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: Path | str | None = None) -> None:
    conn = get_connection(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                salt TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS {ents} (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                completed INTEGER NOT NULL DEFAULT 0,
                priority TEXT NOT NULL DEFAULT 'medium',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            """
        )
        conn.commit()
    finally:
        conn.close()
'''

    files["app/auth.py"] = '''"""PBKDF2 password hashing and HMAC-SHA256 bearer token helpers."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any, Dict, Optional

from app.config import AUTH_SECRET


def hash_password(password: str, salt: Optional[str] = None) -> tuple[str, str]:
    s = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), s.encode("utf-8"), 100_000)
    return s, digest.hex()


def verify_password(password: str, salt: str, expected_hash: str) -> bool:
    _, actual = hash_password(password, salt=salt)
    return hmac.compare_digest(actual, expected_hash)


def issue_token(user_id: int, email: str, ttl_seconds: int = 86400) -> str:
    payload = {"sub": user_id, "email": email, "exp": int(time.time()) + ttl_seconds}
    b64 = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
    sig = hmac.new(AUTH_SECRET.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify_token(token: str) -> Optional[Dict[str, Any]]:
    if not token or "." not in token:
        return None
    try:
        b64, sig = token.split(".", 1)
        expected = hmac.new(AUTH_SECRET.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        payload = json.loads(base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload
    except Exception:
        return None
'''

    files["app/main.py"] = f'''"""{spec.title} — FastAPI backend + web UI generated by AGEN-X."""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from app.auth import hash_password, issue_token, verify_password, verify_token
from app.db import get_connection, init_db

app = FastAPI(title="{spec.title}")
init_db()


class SignupBody(BaseModel):
    name: str
    email: str
    password: str


class LoginBody(BaseModel):
    email: str
    password: str


class ItemCreate(BaseModel):
    title: str
    description: str = ""
    priority: str = "medium"


class ItemUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    completed: Optional[bool] = None
    priority: Optional[str] = None


def get_current_user(authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authentication required.")
    token = authorization.split(" ", 1)[1].strip()
    payload = verify_token(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid or expired token.")
    return payload


@app.get("/health")
def health() -> Dict[str, str]:
    return {{"status": "ok", "app": "{spec.title}"}}


@app.post("/auth/signup", status_code=201)
def signup(body: SignupBody) -> Dict[str, Any]:
    if "@" not in body.email or len(body.password) < 6:
        raise HTTPException(status_code=400, detail="Valid email and 6+ char password required.")
    salt, pwd_hash = hash_password(body.password)
    conn = get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO users (email, name, salt, password_hash) VALUES (?, ?, ?, ?)",
            (body.email.strip().lower(), body.name.strip(), salt, pwd_hash),
        )
        conn.commit()
        uid = cur.lastrowid
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="Email already registered.")
    finally:
        conn.close()
    token = issue_token(uid, body.email.strip().lower())
    return {{"token": token, "user": {{"id": uid, "name": body.name.strip(), "email": body.email.strip().lower()}}}}


@app.post("/auth/login")
def login(body: LoginBody) -> Dict[str, Any]:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM users WHERE email = ?", (body.email.strip().lower(),)
        ).fetchone()
    finally:
        conn.close()
    if not row or not verify_password(body.password, row["salt"], row["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    token = issue_token(row["id"], row["email"])
    return {{"token": token, "user": {{"id": row["id"], "name": row["name"], "email": row["email"]}}}}


@app.get("/api/{ents}")
def list_{ents}(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, List[Dict[str, Any]]]:
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT id, title, description, completed, priority, created_at FROM {ents} WHERE user_id = ? ORDER BY id DESC",
            (user["sub"],),
        ).fetchall()
    finally:
        conn.close()
    return {{"{ents}": [dict(r) for r in rows]}}


@app.post("/api/{ents}", status_code=201)
def create_{ent}(body: ItemCreate, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    if not body.title.strip():
        raise HTTPException(status_code=400, detail="Title cannot be empty.")
    conn = get_connection()
    try:
        cur = conn.execute(
            "INSERT INTO {ents} (user_id, title, description, priority) VALUES (?, ?, ?, ?)",
            (user["sub"], body.title.strip(), body.description.strip(), body.priority),
        )
        conn.commit()
        row = conn.execute(
            "SELECT id, title, description, completed, priority, created_at FROM {ents} WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row)


@app.patch("/api/{ents}/{{item_id}}")
def update_{ent}(
    item_id: int, body: ItemUpdate, user: Dict[str, Any] = Depends(get_current_user)
) -> Dict[str, Any]:
    conn = get_connection()
    try:
        existing = conn.execute(
            "SELECT * FROM {ents} WHERE id = ? AND user_id = ?", (item_id, user["sub"])
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Item not found.")
        title = body.title.strip() if body.title is not None else existing["title"]
        desc = body.description.strip() if body.description is not None else existing["description"]
        comp = int(body.completed) if body.completed is not None else existing["completed"]
        prio = body.priority if body.priority is not None else existing["priority"]
        conn.execute(
            "UPDATE {ents} SET title = ?, description = ?, completed = ?, priority = ? WHERE id = ?",
            (title, desc, comp, prio, item_id),
        )
        conn.commit()
        updated = conn.execute(
            "SELECT id, title, description, completed, priority, created_at FROM {ents} WHERE id = ?",
            (item_id,),
        ).fetchone()
    finally:
        conn.close()
    return dict(updated)


@app.delete("/api/{ents}/{{item_id}}")
def delete_{ent}(item_id: int, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, bool]:
    conn = get_connection()
    try:
        cur = conn.execute("DELETE FROM {ents} WHERE id = ? AND user_id = ?", (item_id, user["sub"]))
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Item not found.")
    finally:
        conn.close()
    return {{"deleted": True}}


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return """<!doctype html>
<html>
<head><meta charset="utf-8"><title>{spec.title}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:680px;margin:40px auto;padding:0 16px;background:#111;color:#eee;}}input,button{{padding:8px 12px;margin:4px;border-radius:6px;border:1px solid #333;background:#1b1b1b;color:#fff;}}button{{background:#c9f364;color:#111;font-weight:700;cursor:pointer;}}</style>
</head>
<body>
<h1>{spec.title}</h1>
<p>Interactive web app scaffolded with user authentication and SQLite persistence.</p>
<div id="auth">
  <input id="email" placeholder="email" />
  <input id="password" type="password" placeholder="password" />
  <button onclick="signup()">Sign Up</button>
  <button onclick="login()">Log In</button>
</div>
<div id="app" style="display:none">
  <input id="title" placeholder="New {ent} title" />
  <button onclick="addItem()">Add</button>
  <ul id="list"></ul>
</div>
<script>
let token = "";
async function signup(){{
  const r = await fetch("/auth/signup", {{method:"POST", headers:{{"Content-Type":"application/json"}}, body:JSON.stringify({{name:"User", email:email.value, password:password.value}})}});
  const d = await r.json(); if(d.token){{token=d.token; showApp();}}
}}
async function login(){{
  const r = await fetch("/auth/login", {{method:"POST", headers:{{"Content-Type":"application/json"}}, body:JSON.stringify({{email:email.value, password:password.value}})}});
  const d = await r.json(); if(d.token){{token=d.token; showApp();}}
}}
async function showApp(){{ auth.style.display="none"; app.style.display="block"; load(); }}
async function load(){{
  const r = await fetch("/api/{ents}", {{headers:{{"Authorization":"Bearer "+token}}}});
  const d = await r.json(); list.innerHTML = (d.{ents}||[]).map(x => `<li>${{x.title}}</li>`).join("");
}}
async function addItem(){{
  await fetch("/api/{ents}", {{method:"POST", headers:{{"Content-Type":"application/json","Authorization":"Bearer "+token}}, body:JSON.stringify({{title:title.value}})}});
  title.value=""; load();
}}
</script>
</body></html>"""
'''

    files["tests/__init__.py"] = ""
    files["tests/test_app.py"] = f'''"""Automated integration tests for {spec.title}."""
import pytest
from fastapi.testclient import TestClient

from app import config, db
from app.main import app


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch):
    test_db = tmp_path / "test_app.db"
    monkeypatch.setattr(config, "DATABASE_PATH", test_db)
    monkeypatch.setattr(db, "DATABASE_PATH", test_db)
    db.init_db(test_db)


def test_health():
    client = TestClient(app)
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


def test_auth_and_crud_isolation():
    client = TestClient(app)

    # Unauthenticated access is blocked
    assert client.get("/api/{ents}").status_code == 401

    # User 1 signs up and creates a {ent}
    s1 = client.post(
        "/auth/signup",
        json={{"name": "Alice", "email": "alice@example.com", "password": "secret123"}},
    )
    assert s1.status_code == 201
    tok1 = s1.json()["token"]
    h1 = {{"Authorization": f"Bearer {{tok1}}"}}

    created = client.post("/api/{ents}", json={{"title": "Ship v1", "priority": "high"}}, headers=h1)
    assert created.status_code == 201
    item_id = created.json()["id"]
    assert created.json()["title"] == "Ship v1"

    # Toggle completion
    patched = client.patch(f"/api/{ents}/{{item_id}}", json={{"completed": True}}, headers=h1)
    assert patched.status_code == 200
    assert patched.json()["completed"] == 1

    # User 2 cannot access or delete User 1's {ent}
    s2 = client.post(
        "/auth/signup",
        json={{"name": "Bob", "email": "bob@example.com", "password": "secret123"}},
    )
    tok2 = s2.json()["token"]
    h2 = {{"Authorization": f"Bearer {{tok2}}"}}
    assert client.get("/api/{ents}", headers=h2).json()["{ents}"] == []
    assert client.delete(f"/api/{ents}/{{item_id}}", headers=h2).status_code == 404

    # User 1 deletes their {ent}
    assert client.delete(f"/api/{ents}/{{item_id}}", headers=h1).status_code == 200
    assert client.get("/api/{ents}", headers=h1).json()["{ents}"] == []

    # Login endpoint works
    login_res = client.post("/auth/login", json={{"email": "alice@example.com", "password": "secret123"}})
    assert login_res.status_code == 200
    assert "token" in login_res.json()
'''

    files["README.md"] = f"""# {spec.title}

Generated autonomously by **AGEN-X** for goal:
> {prompt}

## Project Structure
- `app/main.py` — FastAPI application, auth endpoints (`/auth/signup`, `/auth/login`), CRUD endpoints (`/api/{ents}`), and web UI (`/`)
- `app/auth.py` — PBKDF2-HMAC-SHA256 password hashing & signed bearer tokens
- `app/db.py` — SQLite schema & connection helpers
- `app/config.py` — Environment configuration
- `tests/test_app.py` — Automated API & auth isolation test suite
- `.env.example` — Environment template

## Setup & Run
```bash
pip install -r requirements.txt
uvicorn app.main:app --reload
```

## Run Tests
```bash
pytest -v
```
"""
    return files
