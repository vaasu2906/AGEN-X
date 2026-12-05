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
from typing import Any, Dict, List, Optional

from src.tools.connectors.mail_connector import validate_email_address

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
DEFAULT_USERS_PATH = DATA_DIR / "users.json"
DEFAULT_SECRET_PATH = DATA_DIR / ".auth_secret"

SESSION_COOKIE_NAME = "agenx_session"
CSRF_COOKIE_NAME = "csrf_token"
OAUTH_STATE_COOKIE_NAME = "agenx_oauth_state"
SESSION_TTL_SECONDS = 7 * 24 * 60 * 60

_CACHED_FILE_SECRET: Optional[str] = None
_SECRET_LOCK = threading.Lock()


def _get_signing_secret() -> bytes:
    global _CACHED_FILE_SECRET
    env_secret = os.environ.get("AGENTIC_AUTH_SECRET")
    if env_secret and env_secret.strip():
        return env_secret.strip().encode("utf-8")

    with _SECRET_LOCK:
        if _CACHED_FILE_SECRET:
            return _CACHED_FILE_SECRET.encode("utf-8")
        try:
            DEFAULT_SECRET_PATH.parent.mkdir(parents=True, exist_ok=True)
            if DEFAULT_SECRET_PATH.exists():
                existing = DEFAULT_SECRET_PATH.read_text(encoding="utf-8").strip()
                if len(existing) >= 32:
                    _CACHED_FILE_SECRET = existing
                    return existing.encode("utf-8")
            generated = secrets.token_hex(32)
            DEFAULT_SECRET_PATH.write_text(generated, encoding="utf-8")
            _CACHED_FILE_SECRET = generated
            return generated.encode("utf-8")
        except Exception:
            if not _CACHED_FILE_SECRET:
                _CACHED_FILE_SECRET = secrets.token_hex(32)
            return _CACHED_FILE_SECRET.encode("utf-8")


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
        self.tokens_path = self.store_path.parent / "github_tokens.json"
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
            record["last_login_at"] = int(time.time())
            self._save()
            return self._public_user(record)

    def oauth_login(self, name: Optional[str], email: str, provider: str = "google") -> Dict[str, Any]:
        """Signs in or registers a verified OAuth user (e.g. Google Sign-In)."""
        normalized_email = validate_email_address(email)
        clean_name = (name or "").strip() or normalized_email.split("@")[0].replace(".", " ").title()

        with self._lock:
            self._load()
            existing = self._users.get(normalized_email)
            if existing:
                if name and name.strip() and not existing.get("name"):
                    existing["name"] = clean_name[:80]
                existing["auth_provider"] = provider
                existing["last_login_at"] = int(time.time())
                self._save()
                return self._public_user(existing)

            salt, pwd_hash = _hash_password(secrets.token_hex(24))
            role = "admin" if not self._users else "operator"
            record = {
                "name": clean_name[:80],
                "email": normalized_email,
                "role": role,
                "salt": salt,
                "password_hash": pwd_hash,
                "auth_provider": provider,
                "created_at": int(time.time()),
                "last_login_at": int(time.time()),
            }
            self._users[normalized_email] = record
            self._save()
            return self._public_user(record)

    def list_users(self) -> List[Dict[str, Any]]:
        """Returns public profiles and metadata for all registered users."""
        with self._lock:
            self._load()
            token_map = self._load_token_map()
            results: List[Dict[str, Any]] = []
            for email_key, record in self._users.items():
                pub = self._public_user(record)
                pub["created_at"] = record.get("created_at")
                pub["last_login_at"] = record.get("last_login_at")
                pub["auth_provider"] = record.get("auth_provider", "password")
                pub["has_github_token"] = email_key in token_map
                results.append(pub)
            return results

    def update_user(
        self,
        email: str,
        role: Optional[str] = None,
        name: Optional[str] = None,
        password: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Updates an existing user's role, display name, or password (admin action)."""
        normalized_email = validate_email_address(email)
        with self._lock:
            self._load()
            record = self._users.get(normalized_email)
            if not record:
                raise KeyError(f"User '{normalized_email}' not found.")
            if role is not None:
                clean_role = str(role).strip().lower()
                if clean_role not in {"admin", "operator", "user"}:
                    raise ValueError("Role must be 'admin', 'operator', or 'user'.")
                record["role"] = clean_role
            if name is not None and name.strip():
                record["name"] = name.strip()[:80]
            if password is not None and password != "":
                if len(password) < 6:
                    raise ValueError("Password must be at least 6 characters long.")
                salt, pwd_hash = _hash_password(password)
                record["salt"] = salt
                record["password_hash"] = pwd_hash
            self._save()
            return self._public_user(record)

    def delete_user(self, email: str) -> None:
        normalized_email = validate_email_address(email)
        with self._lock:
            self._load()
            if normalized_email not in self._users:
                raise KeyError(f"User '{normalized_email}' not found.")
            del self._users[normalized_email]
            self._save()
            tokens = self._load_token_map()
            if normalized_email in tokens:
                del tokens[normalized_email]
                self._save_token_map(tokens)

    @staticmethod
    def _seal_token(plaintext: str) -> str:
        raw = plaintext.encode("utf-8")
        key = hashlib.sha256(_get_signing_secret() + b":gh-token-vault").digest()
        stream = bytearray()
        counter = 0
        while len(stream) < len(raw):
            block = hmac.new(key, counter.to_bytes(4, "big"), hashlib.sha256).digest()
            stream.extend(block)
            counter += 1
        cipher = bytes(b ^ stream[i] for i, b in enumerate(raw))
        tag = hmac.new(key, cipher, hashlib.sha256).hexdigest()
        return f"{base64.urlsafe_b64encode(cipher).decode('ascii')}.{tag}"

    @staticmethod
    def _unseal_token(sealed: str) -> Optional[str]:
        if not sealed or "." not in sealed:
            return None
        try:
            b64_cipher, tag = sealed.split(".", 1)
            cipher = base64.urlsafe_b64decode(b64_cipher.encode("ascii"))
            key = hashlib.sha256(_get_signing_secret() + b":gh-token-vault").digest()
            expected_tag = hmac.new(key, cipher, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(tag, expected_tag):
                return None
            stream = bytearray()
            counter = 0
            while len(stream) < len(cipher):
                block = hmac.new(key, counter.to_bytes(4, "big"), hashlib.sha256).digest()
                stream.extend(block)
                counter += 1
            raw = bytes(b ^ stream[i] for i, b in enumerate(cipher))
            return raw.decode("utf-8")
        except Exception:
            return None

    def _load_token_map(self) -> Dict[str, str]:
        if not self.tokens_path.exists():
            return {}
        try:
            data = json.loads(self.tokens_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_token_map(self, data: Dict[str, str]) -> None:
        tmp = self.tokens_path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        tmp.replace(self.tokens_path)

    def save_github_token(self, email: str, token: str) -> None:
        normalized_email = validate_email_address(email)
        clean_tok = (token or "").strip()
        if not clean_tok:
            raise ValueError("GitHub token must not be empty.")
        with self._lock:
            tokens = self._load_token_map()
            tokens[normalized_email] = self._seal_token(clean_tok)
            self._save_token_map(tokens)

    def get_github_token(self, email: Optional[str]) -> Optional[str]:
        if not email:
            return None
        try:
            normalized_email = validate_email_address(email)
        except ValueError:
            return None
        with self._lock:
            tokens = self._load_token_map()
            sealed = tokens.get(normalized_email)
        return self._unseal_token(sealed) if sealed else None

    def clear_github_token(self, email: Optional[str]) -> None:
        if not email:
            return
        try:
            normalized_email = validate_email_address(email)
        except ValueError:
            return
        with self._lock:
            tokens = self._load_token_map()
            if normalized_email in tokens:
                del tokens[normalized_email]
                self._save_token_map(tokens)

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
