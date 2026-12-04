"""
Per-user session authentication & credential store.

Replaces the hardcoded owner identity in /api/auth/me with real per-user
registration, PBKDF2-HMAC-SHA256 password hashing, and HMAC-SHA256 signed
HttpOnly session cookies backed by data/users.json.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from src.tools.connectors.mail_connector import validate_email_address

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
DEFAULT_USERS_PATH = DATA_DIR / "users.json"

SESSION_COOKIE_NAME = "agenx_session"
CSRF_COOKIE_NAME = "csrf_token"
SESSION_TTL_SECONDS = 7 * 24 * 60 * 60

# Process-local fallback secret when AGENTIC_AUTH_SECRET is not set in .env
_EPHEMERAL_SECRET = secrets.token_hex(32)


def _get_signing_secret() -> bytes:
    secret = os.environ.get("AGENTIC_AUTH_SECRET") or _EPHEMERAL_SECRET
    return secret.encode("utf-8")


def _hash_password(password: str, salt: Optional[str] = None) -> tuple[str, str]:
    salt_hex = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt_hex.encode("utf-8"), 120_000
    )
    return salt_hex, dk.hex()


def _verify_password(password: str, salt_hex: str, expected_hex: str) -> bool:
    _, actual_hex = _hash_password(password, salt=salt_hex)
    return hmac.compare_digest(actual_hex, expected_hex)


class UserSessionManager:
    """Manages per-user accounts and signed session tokens."""

    def __init__(self, store_path: Path | str = DEFAULT_USERS_PATH):
        self.store_path = Path(store_path)
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._users: Dict[str, Dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if not self.store_path.exists():
            return
        try:
            with open(self.store_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self._users = data
        except Exception:
            self._users = {}

    def _save(self) -> None:
        tmp = self.store_path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._users, f, indent=2)
        tmp.replace(self.store_path)

    @staticmethod
    def _public_user(record: Dict[str, Any]) -> Dict[str, Any]:
        name = record["name"]
        return {
            "name": name,
            "email": record["email"],
            "role": record.get("role", "operator"),
            "avatar": (name[0].upper() if name else "U"),
        }

    def signup(self, name: Optional[str], email: str, password: str) -> Dict[str, Any]:
        normalized_email = validate_email_address(email)
        if not password or len(password) < 6:
            raise ValueError("Password must be at least 6 characters long.")
        clean_name = (name or "").strip() or normalized_email.split("@")[0].replace(".", " ").title()

        with self._lock:
            self._load()
            if normalized_email in self._users:
                raise ValueError("An account with this email already exists. Please sign in.")
            salt, pwd_hash = _hash_password(password)
            # First account on a fresh workspace becomes admin; subsequent accounts get operator
            role = "admin" if not self._users else "operator"
            record = {
                "name": clean_name[:80],
                "email": normalized_email,
                "role": role,
                "salt": salt,
                "password_hash": pwd_hash,
                "created_at": int(time.time()),
            }
            self._users[normalized_email] = record
            self._save()
        return self._public_user(record)

    def login(self, email: str, password: str) -> Dict[str, Any]:
        normalized_email = validate_email_address(email)
        if not password:
            raise ValueError("Password is required.")

        with self._lock:
            self._load()
            record = self._users.get(normalized_email)
            if not record or not _verify_password(
                password, record["salt"], record["password_hash"]
            ):
                raise PermissionError("Invalid email or password.")
            return self._public_user(record)

    def get_user(self, email: str) -> Optional[Dict[str, Any]]:
        try:
            normalized_email = validate_email_address(email)
        except ValueError:
            return None
        with self._lock:
            self._load()
            record = self._users.get(normalized_email)
            return self._public_user(record) if record else None

    @staticmethod
    def create_session_token(user: Dict[str, Any]) -> str:
        payload = {
            "email": user["email"],
            "name": user["name"],
            "role": user.get("role", "operator"),
            "exp": int(time.time()) + SESSION_TTL_SECONDS,
        }
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        b64 = base64.urlsafe_b64encode(raw).decode("ascii")
        sig = hmac.new(_get_signing_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{b64}.{sig}"

    def verify_session_token(self, token: Optional[str]) -> Optional[Dict[str, Any]]:
        if not token or "." not in token:
            return None
        try:
            b64, sig = token.split(".", 1)
            expected_sig = hmac.new(
                _get_signing_secret(), b64.encode("ascii"), hashlib.sha256
            ).hexdigest()
            if not hmac.compare_digest(sig, expected_sig):
                return None
            payload = json.loads(base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8"))
            if int(payload.get("exp", 0)) < int(time.time()):
                return None
            email = payload.get("email")
            if not email:
                return None
            # Verify user record if present, or fall back to signed payload
            existing = self.get_user(email)
            if existing:
                return existing
            name = payload.get("name") or email.split("@")[0]
            return {
                "name": name,
                "email": email,
                "role": payload.get("role", "operator"),
                "avatar": name[0].upper(),
            }
        except Exception:
            return None


user_manager = UserSessionManager()
