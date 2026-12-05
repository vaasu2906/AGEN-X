"""
DOTS Railway Booking Agent (Planner - Executor - Critic + Governed HITL Payment).

Built specifically for time-sensitive Indian Railway (IRCTC) Tatkal workflows
using a safe sandboxed/simulated IRCTC provider with strict guardrails:
- Never solves, automates, or bypasses CAPTCHAs (pauses at CAPTCHA_HANDOFF for human completion).
- Never charges funds without either real-time HITL Mode A approval (90s window) or an explicit
  Mode B pre-authorized max_budget_limit checked by the Critic.
- Automatically switches to a secondary train if primary availability drops to REGRET or TQWL > 10.
- Logs every state transition to both booking history and SHA-256 hash-chained AuditLogger.
"""
from __future__ import annotations

import datetime
import json
import random
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.llm.client import LLMClient, LLMUnavailableError
from src.llm.gateway import ModelGateway
from src.observability.audit_logger import AuditLogger, audit_logger as default_audit_logger

DATA_DIR = Path(__file__).resolve().parents[3] / "data"
DEFAULT_RAILWAY_BOOKINGS_PATH = DATA_DIR / "railway_bookings.json"
DEFAULT_RAILWAY_VAULT_PATH = DATA_DIR / "railway_vault.json"

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

AC_CLASSES = {"1A", "2A", "3A", "3E", "CC", "EC"}
NON_AC_CLASSES = {"SL", "2S"}
ALL_CLASSES = AC_CLASSES | NON_AC_CLASSES

# Official Indian Railway station code directory (extendable)
STATION_DIRECTORY: List[Dict[str, Any]] = [
    {"code": "SRE", "name": "Saharanpur", "aliases": ["saharanpur", "sre"]},
    {"code": "GZB", "name": "Ghaziabad", "aliases": ["ghaziabad", "gzb"]},
    {"code": "NDLS", "name": "New Delhi", "aliases": ["new delhi", "ndls"]},
    {"code": "DLI", "name": "Old Delhi", "aliases": ["delhi", "old delhi", "dli"]},
    {"code": "NZM", "name": "Hazrat Nizamuddin", "aliases": ["nizamuddin", "hazrat nizamuddin", "nzm"]},
    {"code": "ANVT", "name": "Anand Vihar Terminal", "aliases": ["anand vihar", "anvt"]},
    {"code": "MTC", "name": "Meerut City", "aliases": ["meerut", "meerut city", "mtc"]},
    {"code": "MOZ", "name": "Muzaffarnagar", "aliases": ["muzaffarnagar", "moz"]},
    {"code": "RK", "name": "Roorkee", "aliases": ["roorkee", "rk"]},
    {"code": "HW", "name": "Haridwar", "aliases": ["haridwar", "hw"]},
    {"code": "DDN", "name": "Dehradun", "aliases": ["dehradun", "ddn"]},
    {"code": "UMB", "name": "Ambala Cantt", "aliases": ["ambala", "ambala cantt", "umb"]},
    {"code": "CDG", "name": "Chandigarh", "aliases": ["chandigarh", "cdg"]},
    {"code": "ASR", "name": "Amritsar", "aliases": ["amritsar", "asr"]},
    {"code": "LDH", "name": "Ludhiana", "aliases": ["ludhiana", "ldh"]},
    {"code": "LKO", "name": "Lucknow NR", "aliases": ["lucknow", "lko", "charbagh"]},
    {"code": "CNB", "name": "Kanpur Central", "aliases": ["kanpur", "kanpur central", "cnb"]},
    {"code": "PRYJ", "name": "Prayagraj Jn", "aliases": ["prayagraj", "allahabad", "pryj"]},
    {"code": "BSB", "name": "Varanasi Jn", "aliases": ["varanasi", "banaras", "bsb"]},
    {"code": "PNBE", "name": "Patna Jn", "aliases": ["patna", "pnbe"]},
    {"code": "HWH", "name": "Howrah Jn", "aliases": ["howrah", "kolkata", "calcutta", "hwh"]},
    {"code": "MMCT", "name": "Mumbai Central", "aliases": ["mumbai central", "mumbai", "mmct", "bct"]},
    {"code": "CSMT", "name": "Mumbai CSMT", "aliases": ["csmt", "vt", "mumbai csmt"]},
    {"code": "PUNE", "name": "Pune Jn", "aliases": ["pune", "pune jn"]},
    {"code": "ADI", "name": "Ahmedabad Jn", "aliases": ["ahmedabad", "adi"]},
    {"code": "JP", "name": "Jaipur Jn", "aliases": ["jaipur", "jp"]},
    {"code": "AGC", "name": "Agra Cantt", "aliases": ["agra", "agra cantt", "agc"]},
    {"code": "BPL", "name": "Bhopal Jn", "aliases": ["bhopal", "bpl"]},
    {"code": "SBC", "name": "KSR Bengaluru", "aliases": ["bengaluru", "bangalore", "sbc"]},
    {"code": "MAS", "name": "Mgr Chennai Ctrl", "aliases": ["chennai", "madras", "mas"]},
    {"code": "SC", "name": "Secunderabad Jn", "aliases": ["hyderabad", "secunderabad", "sc"]},
]

_ALIAS_TO_STATION: Dict[str, Dict[str, Any]] = {}
for _st in STATION_DIRECTORY:
    _ALIAS_TO_STATION[_st["code"].lower()] = _st
    _ALIAS_TO_STATION[_st["name"].lower()] = _st
    for _al in _st["aliases"]:
        _ALIAS_TO_STATION[_al.lower()] = _st

# Curated corridor train schedules (with fallback synthesis for arbitrary station pairs)
CORRIDOR_TRAINS: Dict[Tuple[str, str], List[Dict[str, Any]]] = {
    ("SRE", "GZB"): [
        {
            "train_no": "12056",
            "train_name": "NDLS JAN SHATABDI",
            "departure": "07:45",
            "arrival": "10:15",
            "classes": ["CC", "2S", "3A"],
            "base_fares": {"3A": 890.0, "2A": 1240.0, "1A": 1890.0, "CC": 540.0, "SL": 360.0, "2S": 210.0},
            "availability": {"status": "CNF", "seats": 18, "waitlist": 0},
        },
        {
            "train_no": "12904",
            "train_name": "GOLDEN TEMPLE ML",
            "departure": "00:20",
            "arrival": "02:55",
            "classes": ["1A", "2A", "3A", "3E", "SL"],
            "base_fares": {"3A": 920.0, "2A": 1290.0, "1A": 1950.0, "SL": 385.0},
            "availability": {"status": "CNF", "seats": 24, "waitlist": 0},
        },
        {
            "train_no": "14522",
            "train_name": "UMB DLI EXP",
            "departure": "09:15",
            "arrival": "12:10",
            "classes": ["3A", "SL", "CC"],
            "base_fares": {"3A": 860.0, "SL": 340.0, "CC": 510.0},
            "availability": {"status": "CNF", "seats": 12, "waitlist": 0},
        },
    ],
    ("NDLS", "LKO"): [
        {
            "train_no": "12004",
            "train_name": "LJN SWARNA SHTBDI",
            "departure": "06:10",
            "arrival": "12:55",
            "classes": ["CC", "EC", "3A"],
            "base_fares": {"CC": 1290.0, "EC": 2340.0, "3A": 1450.0, "2A": 1980.0, "SL": 620.0},
            "availability": {"status": "CNF", "seats": 14, "waitlist": 0},
        },
        {
            "train_no": "12230",
            "train_name": "LUCKNOW MAIL",
            "departure": "22:00",
            "arrival": "06:45",
            "classes": ["1A", "2A", "3A", "SL"],
            "base_fares": {"3A": 1390.0, "2A": 1920.0, "1A": 2950.0, "SL": 595.0},
            "availability": {"status": "CNF", "seats": 22, "waitlist": 0},
        },
    ],
}


def _now_ist() -> datetime.datetime:
    return datetime.datetime.now(IST)


def _iso_utc() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _resolve_station(raw: str) -> Optional[Dict[str, str]]:
    clean = re.sub(r"[^a-zA-Z0-9\s]", " ", (raw or "").strip()).strip()
    if not clean:
        return None
    low = clean.lower()
    if low in _ALIAS_TO_STATION:
        st = _ALIAS_TO_STATION[low]
        return {"code": st["code"], "name": st["name"]}
    # Partial alias match
    for alias, st in _ALIAS_TO_STATION.items():
        if len(alias) >= 4 and alias in low:
            return {"code": st["code"], "name": st["name"]}
    # Accept explicit 2-5 uppercase station code
    code_match = re.fullmatch(r"[A-Z]{2,5}", clean.upper())
    if code_match and len(clean) <= 5:
        return {"code": clean.upper(), "name": clean.upper()}
    return None


def search_stations(query: str = "") -> List[Dict[str, Any]]:
    q = (query or "").strip().lower()
    if not q:
        return [
            {"code": s["code"], "name": s["name"], "aliases": s["aliases"]}
            for s in STATION_DIRECTORY
        ]
    return [
        {"code": s["code"], "name": s["name"], "aliases": s["aliases"]}
        for s in STATION_DIRECTORY
        if q in s["code"].lower() or q in s["name"].lower() or any(q in a for a in s["aliases"])
    ]


def _resolve_journey_date(text: str, explicit_date: Optional[str] = None, now_ist: Optional[datetime.datetime] = None) -> Optional[str]:
    ref = now_ist or _now_ist()
    if explicit_date and explicit_date.strip():
        s = explicit_date.strip()
        if s.lower() == "today":
            return ref.date().isoformat()
        if s.lower() == "tomorrow":
            return (ref.date() + datetime.timedelta(days=1)).isoformat()
        for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
            try:
                return datetime.datetime.strptime(s, fmt).date().isoformat()
            except ValueError:
                continue

    low = (text or "").lower()
    if "day after tomorrow" in low:
        return (ref.date() + datetime.timedelta(days=2)).isoformat()
    if "tomorrow" in low or "tmrw" in low:
        return (ref.date() + datetime.timedelta(days=1)).isoformat()
    if "today" in low or "tonight" in low:
        return ref.date().isoformat()

    iso_m = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text or "")
    if iso_m:
        return iso_m.group(1)
    dmy_m = re.search(r"\b(\d{1,2})[-/](\d{1,2})[-/](20\d{2})\b", text or "")
    if dmy_m:
        d, m, y = int(dmy_m.group(1)), int(dmy_m.group(2)), int(dmy_m.group(3))
        try:
            return datetime.date(y, m, d).isoformat()
        except ValueError:
            pass
    return None


def _extract_class_and_ambiguous(text: str, explicit_class: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    if explicit_class and explicit_class.strip().upper() in ALL_CLASSES:
        return explicit_class.strip().upper(), None

    low = (text or "").lower()
    class_patterns: List[Tuple[str, str]] = [
        (r"\b1a\b|\bfirst ac\b|\b1st ac\b", "1A"),
        (r"\b2a\b|\bsecond ac\b|\b2nd ac\b", "2A"),
        (r"\b3e\b|\b3rd ac economy\b|\bac economy\b", "3E"),
        (r"\b3a\b|\bthird ac\b|\b3rd ac\b", "3A"),
        (r"\bec\b|\bexecutive chair\b", "EC"),
        (r"\bcc\b|\bchair car\b", "CC"),
        (r"\b2s\b|\bsecond sitting\b", "2S"),
        (r"\bsl\b|\bsleeper\b", "SL"),
    ]
    for pat, code in class_patterns:
        if re.search(pat, low):
            return code, None

    if re.search(r"\bac\b", low):
        return "3A", None

    # Exact Tatkal window inference rule
    if re.search(r"\b(?:sharp\s*)?10(?::00)?\s*am\b", low):
        return "3A", "Inferred AC class (3A) from '10 AM' Tatkal window."
    if re.search(r"\b(?:sharp\s*)?11(?::00)?\s*am\b", low):
        return "SL", "Inferred Sleeper class (SL) from '11 AM' Tatkal window."

    return None, None


def compute_tatkal_window(journey_date: str, travel_class: str) -> Dict[str, str]:
    """Computes pre-warm and sharp submission IST timestamps for a journey date."""
    cls = (travel_class or "3A").upper()
    is_ac = cls in AC_CLASSES
    # Tatkal opens one day prior to journey date
    j_date = datetime.date.fromisoformat(journey_date)
    tatkal_open_date = j_date - datetime.timedelta(days=1)

    prewarm_time = "09:59:45" if is_ac else "10:59:45"
    submit_time = "10:00:00" if is_ac else "11:00:00"
    prewarm_label = "09:59:45 AM IST" if is_ac else "10:59:45 AM IST"
    submit_label = "10:00:00 AM IST" if is_ac else "11:00:00 AM IST"
    precheck_time = "09:45:00" if is_ac else "10:45:00"

    return {
        "tatkal_booking_date": tatkal_open_date.isoformat(),
        "pre_check_at": f"{tatkal_open_date.isoformat()}T{precheck_time}+05:30",
        "pre_warm_at": f"{tatkal_open_date.isoformat()}T{prewarm_time}+05:30",
        "submit_at": f"{tatkal_open_date.isoformat()}T{submit_time}+05:30",
        "execution_label": prewarm_label,
        "submit_label": submit_label,
        "window_category": "AC" if is_ac else "NON_AC",
    }


def _corridor_trains_for(origin_code: str, dest_code: str, preferred_trains: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    trains = CORRIDOR_TRAINS.get((origin_code, dest_code))
    if not trains:
        trains = [
            {
                "train_no": "12952",
                "train_name": f"{origin_code}-{dest_code} SUPERFAST EXP",
                "departure": "08:30",
                "arrival": "14:40",
                "classes": ["1A", "2A", "3A", "3E", "CC", "EC", "SL", "2S"],
                "base_fares": {"1A": 2450.0, "2A": 1650.0, "3A": 1120.0, "3E": 990.0, "CC": 780.0, "EC": 1490.0, "SL": 460.0, "2S": 240.0},
                "availability": {"status": "CNF", "seats": 16, "waitlist": 0},
            },
            {
                "train_no": "12418",
                "train_name": f"{origin_code}-{dest_code} EXPRESS",
                "departure": "16:15",
                "arrival": "22:35",
                "classes": ["2A", "3A", "CC", "SL", "2S"],
                "base_fares": {"2A": 1580.0, "3A": 1060.0, "CC": 740.0, "SL": 430.0, "2S": 220.0},
                "availability": {"status": "CNF", "seats": 21, "waitlist": 0},
            },
        ]
    cloned = [json.loads(json.dumps(t)) for t in trains]
    if preferred_trains:
        pref_set = {str(p).strip().upper() for p in preferred_trains if str(p).strip()}
        cloned.sort(
            key=lambda t: (
                0 if (t["train_no"].upper() in pref_set or t["train_name"].upper() in pref_set) else 1
            )
        )
    return cloned


class RailwayVaultStore:
    """Thread-safe local vault for passenger manifests, wallet settings, and IRCTC handle (no plaintext secrets in defaults)."""

    def __init__(self, store_path: Path | str = DEFAULT_RAILWAY_VAULT_PATH):
        self.store_path = Path(store_path)
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._data: Dict[str, Any] = self._default_data()
        self._load()

    @staticmethod
    def _default_data() -> Dict[str, Any]:
        return {
            "irctc_username_env": "IRCTC_USERNAME",
            "contact_phone": "",
            "destination_address": "",
            "upi_id": "",
            "wallet_balance": 10000.0,
            "default_payment_mode": "UPI_APPROVAL",  # UPI_APPROVAL | WALLET_AUTO_DEBIT
            "auto_debit": False,
            "max_budget_limit": 2000.0,
            "confirm_berths_only": True,
            "passengers": [],
        }

    def _load(self) -> None:
        if not self.store_path.exists():
            return
        try:
            loaded = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self._data = {**self._default_data(), **loaded}
        except Exception:
            self._data = self._default_data()

    def _save(self) -> None:
        tmp = self.store_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
        tmp.replace(self.store_path)

    def get(self) -> Dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._data))

    def update(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            for field_name in (
                "irctc_username_env",
                "contact_phone",
                "destination_address",
                "upi_id",
                "default_payment_mode",
            ):
                if field_name in patch and patch[field_name] is not None:
                    self._data[field_name] = str(patch[field_name]).strip()

            if "wallet_balance" in patch and patch["wallet_balance"] is not None:
                self._data["wallet_balance"] = max(0.0, float(patch["wallet_balance"]))
            if "max_budget_limit" in patch and patch["max_budget_limit"] is not None:
                self._data["max_budget_limit"] = max(0.0, float(patch["max_budget_limit"]))
            if "auto_debit" in patch and patch["auto_debit"] is not None:
                self._data["auto_debit"] = bool(patch["auto_debit"])
            if "confirm_berths_only" in patch and patch["confirm_berths_only"] is not None:
                self._data["confirm_berths_only"] = bool(patch["confirm_berths_only"])
            if "passengers" in patch and isinstance(patch["passengers"], list):
                cleaned: List[Dict[str, Any]] = []
                for p in patch["passengers"]:
                    if not isinstance(p, dict) or not (p.get("name") or "").strip():
                        continue
                    cleaned.append(
                        {
                            "name": str(p["name"]).strip(),
                            "age": int(p.get("age") or 0),
                            "gender": str(p.get("gender") or "").strip().upper(),
                            "berth_preference": str(p.get("berth_preference") or "NO_PREFERENCE").strip().upper(),
                            "id_type": str(p.get("id_type") or "AADHAAR").strip().upper(),
                            "id_last4": str(p.get("id_last4") or "").strip()[-4:],
                        }
                    )
                self._data["passengers"] = cleaned

            self._save()
            return json.loads(json.dumps(self._data))


@dataclass
class RailwayBookingJob:
    booking_id: str
    command: str
    origin_code: str = ""
    origin_name: str = ""
    destination_code: str = ""
    destination_name: str = ""
    journey_date: str = ""
    quota: str = "TATKAL"
    travel_class: str = ""
    preferred_trains: List[str] = field(default_factory=list)
    passengers: List[Dict[str, Any]] = field(default_factory=list)
    payment_mode: str = "UPI_APPROVAL"  # UPI_APPROVAL | WALLET_AUTO_DEBIT
    auto_debit: bool = False
    max_budget_limit: Optional[float] = None
    confirm_berths_only: bool = True
    window_info: Dict[str, Any] = field(default_factory=dict)
    candidate_trains: List[Dict[str, Any]] = field(default_factory=list)
    selected_train: Optional[Dict[str, Any]] = None
    execution_mode: str = "sandbox_sim"  # sandbox_sim | assisted_live
    assisted_handoff: Optional[Dict[str, Any]] = None
    status: str = "PARSED"  # PARSED | AWAITING_DETAILS | SCHEDULED | PRE_WARMED | FORM_FILLED | CAPTCHA_HANDOFF | LIVE_CHECKOUT_HANDOFF | PAYMENT_PENDING | CONFIRMED | FAILED | CANCELLED
    missing_fields: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    audit_events: List[Dict[str, Any]] = field(default_factory=list)
    captcha_required: bool = True
    captcha_completed: bool = False
    payment_request: Optional[Dict[str, Any]] = None
    pnr: Optional[str] = None
    ticket_summary: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    user_email: Optional[str] = None
    created_at: str = field(default_factory=_iso_utc)
    updated_at: str = field(default_factory=_iso_utc)

    def format_confirmation_summary(self) -> str:
        origin_label = f"{self.origin_name} ({self.origin_code})" if self.origin_code else "Unknown"
        dest_label = f"{self.destination_name} ({self.destination_code})" if self.destination_code else "Unknown"
        exec_label = self.window_info.get("execution_label") or "09:59:45 AM IST"
        pax_lines = (
            "; ".join(
                f"{p.get('name')}, {p.get('age')}, {p.get('gender')}"
                for p in (self.passengers or [])
            )
            or "Pending Vault Profile"
        )
        pay_label = (
            f"Wallet Auto-Debit (Cap: ₹{int(self.max_budget_limit or 0)})"
            if self.payment_mode == "WALLET_AUTO_DEBIT" and self.auto_debit
            else "UPI Approval Request"
        )
        status_line = (
            "`SCHEDULED — Ready for Tatkal Window`"
            if self.status == "SCHEDULED"
            else f"`{self.status}`"
        )
        return (
            f"- **Route:** {origin_label} → {dest_label}\n"
            f"- **Date & Window:** {self.journey_date or 'TBD'} | Execution at {exec_label}\n"
            f"- **Class & Quota:** {self.travel_class or 'TBD'} | {self.quota}\n"
            f"- **Passenger(s):** {pax_lines}\n"
            f"- **Payment Mode:** {pay_label}\n"
            f"- **Status:** {status_line}"
        )

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["confirmation_summary"] = self.format_confirmation_summary()
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RailwayBookingJob":
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})


class DotsRailwayManager:
    """Autonomous Planner -> Scheduler/Pre-Warm -> Executor -> Critic engine for Tatkal booking."""

    def __init__(
        self,
        store_path: Path | str = DEFAULT_RAILWAY_BOOKINGS_PATH,
        vault_path: Path | str = DEFAULT_RAILWAY_VAULT_PATH,
        auditor: Optional[AuditLogger] = None,
        gateway: Optional[ModelGateway] = None,
    ):
        self.store_path = Path(store_path)
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.vault = RailwayVaultStore(store_path=vault_path)
        self.auditor = auditor or default_audit_logger
        self.gateway = gateway or ModelGateway(role="planner", request_timeout=20.0)
        self._lock = threading.Lock()
        self._jobs: Dict[str, RailwayBookingJob] = {}
        self._load()

    def _llm_parse_booking(
        self, command: str, ref_ist: datetime.datetime
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Uses local Hermes / configured Planner LLM to extract Tatkal entities, falling back cleanly if offline."""
        system = (
            "You are the DOTS Railway Tatkal Booking Planner. Extract booking parameters from the user's request.\n"
            f"Current IST date: {ref_ist.date().isoformat()}.\n"
            "Return ONLY ONE JSON object:\n"
            '{"origin": "station name or code or null", "destination": "station name or code or null", '
            '"journey_date": "YYYY-MM-DD or null", "travel_class": "1A|2A|3A|3E|CC|EC|SL|2S or null", '
            '"quota": "TATKAL|PREMIUM_TATKAL|GENERAL", "preferred_trains": [], '
            '"auto_debit": false, "max_budget_limit": null}'
        )
        try:
            resp = self.gateway.generate(
                role="planner", system=system, user=command, max_tokens=350, temperature=0.0
            )
            parsed = LLMClient.extract_json(resp.text)
            raw_info = resp.raw or {}
            model_tag = f"{raw_info.get('backend', 'llm')}:{raw_info.get('model', 'hermes')}"
            return parsed, model_tag
        except (LLMUnavailableError, Exception):
            return None, None

    def _load(self) -> None:
        if not self.store_path.exists():
            return
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                for item in raw:
                    job = RailwayBookingJob.from_dict(item)
                    self._jobs[job.booking_id] = job
        except Exception:
            self._jobs = {}

    def _save(self) -> None:
        payload = [j.to_dict() for j in self._jobs.values()]
        tmp = self.store_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self.store_path)

    def _transition(
        self,
        job: RailwayBookingJob,
        new_status: str,
        detail: str = "",
        actor: str = "dots_agent",
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        job.status = new_status
        job.updated_at = _iso_utc()
        ev = {
            "state": new_status,
            "timestamp": job.updated_at,
            "detail": detail,
            **(extra or {}),
        }
        job.audit_events.append(ev)
        self.auditor.log(
            job.booking_id,
            {"type": f"railway_{new_status.lower()}", "detail": detail, **(extra or {})},
            actor=actor,
        )

    def list_bookings(self) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._jobs.values())
        items.sort(key=lambda x: x.created_at, reverse=True)
        return [j.to_dict() for j in items]

    def get_booking(self, booking_id: str) -> Optional[RailwayBookingJob]:
        with self._lock:
            return self._jobs.get(booking_id)

    @staticmethod
    def _extract_route_from_text(text: str) -> Tuple[Optional[Dict[str, str]], Optional[Dict[str, str]]]:
        m = re.search(
            r"\bfrom\s+([a-zA-Z0-9\s]{2,32}?)\s+(?:to|->|→)\s+([a-zA-Z0-9\s]{2,32}?)(?:\s+(?:for|on|in|tomorrow|today|with|sharp|via|by|tatkal|train)|[.,;!?]|$)",
            text or "",
            flags=re.IGNORECASE,
        )
        if m:
            orig = _resolve_station(m.group(1))
            dest = _resolve_station(m.group(2))
            return orig, dest
        m2 = re.search(r"\b([A-Za-z]{2,20})\s*(?:to|->|→)\s*([A-Za-z]{2,20})\b", text or "", flags=re.IGNORECASE)
        if m2:
            return _resolve_station(m2.group(1)), _resolve_station(m2.group(2))
        return None, None

    def plan_and_create(
        self,
        command: str,
        origin: Optional[str] = None,
        destination: Optional[str] = None,
        journey_date: Optional[str] = None,
        travel_class: Optional[str] = None,
        quota: Optional[str] = None,
        preferred_trains: Optional[List[str]] = None,
        passengers: Optional[List[Dict[str, Any]]] = None,
        payment_mode: Optional[str] = None,
        auto_debit: Optional[bool] = None,
        max_budget_limit: Optional[float] = None,
        confirm_berths_only: Optional[bool] = None,
        require_captcha_handoff: bool = True,
        execution_mode: str = "sandbox_sim",
        user_email: Optional[str] = None,
        now_ist: Optional[datetime.datetime] = None,
    ) -> RailwayBookingJob:
        """Planner phase: extracts entities, loads passenger vault, validates completeness, and schedules Tatkal window."""
        clean_cmd = (command or "").strip()
        if not clean_cmd and not (origin and destination):
            raise ValueError("Provide a booking command or explicit origin and destination stations.")

        vault_data = self.vault.get()
        ref_ist = now_ist or _now_ist()

        # Ask local Hermes / Planner LLM to extract entities first (falls back deterministically if offline)
        llm_data, llm_tag = (self._llm_parse_booking(clean_cmd, ref_ist) if clean_cmd else (None, None))
        llm_data = llm_data or {}

        # 1. Extract route
        orig_obj = _resolve_station(origin) if origin else None
        dest_obj = _resolve_station(destination) if destination else None
        if not orig_obj or not dest_obj:
            p_orig, p_dest = self._extract_route_from_text(clean_cmd)
            orig_obj = orig_obj or p_orig or (
                _resolve_station(str(llm_data.get("origin"))) if llm_data.get("origin") else None
            )
            dest_obj = dest_obj or p_dest or (
                _resolve_station(str(llm_data.get("destination"))) if llm_data.get("destination") else None
            )

        # 2. Extract journey date & quota & class
        resolved_date = _resolve_journey_date(
            clean_cmd,
            explicit_date=journey_date or (str(llm_data["journey_date"]) if llm_data.get("journey_date") else None),
            now_ist=ref_ist,
        )
        llm_quota = str(llm_data.get("quota") or "").strip().upper()
        resolved_quota = (
            quota
            or (
                "PREMIUM_TATKAL"
                if "premium tatkal" in clean_cmd.lower()
                else (llm_quota if llm_quota in ("TATKAL", "PREMIUM_TATKAL", "GENERAL") else "TATKAL")
            )
        ).upper()
        llm_cls = str(llm_data.get("travel_class") or "").strip().upper()
        resolved_class, class_note = _extract_class_and_ambiguous(
            clean_cmd,
            explicit_class=travel_class or (llm_cls if llm_cls in ALL_CLASSES else None),
        )

        # 3. Preferred trains (if any mentioned explicitly like 12056)
        trains_mentioned = list(preferred_trains or llm_data.get("preferred_trains") or [])
        for tm in re.findall(r"\b(\d{5})\b", clean_cmd):
            if tm not in trains_mentioned:
                trains_mentioned.append(tm)

        # 4. Passenger manifest (explicit -> vault)
        resolved_pax = list(passengers if passengers is not None else vault_data.get("passengers") or [])

        # 5. Payment authorization settings
        cmd_low = clean_cmd.lower()
        resolved_auto_debit = (
            bool(auto_debit)
            if auto_debit is not None
            else ("auto debit" in cmd_low or "auto_debit" in cmd_low or "wallet auto" in cmd_low or bool(vault_data.get("auto_debit")))
        )
        budget_match = re.search(r"(?:max\s*budget|cap|limit|under|upto)\s*(?:rs\.?|inr|₹)?\s*(\d+(?:\.\d+)?)", cmd_low)
        resolved_budget = (
            float(max_budget_limit)
            if max_budget_limit is not None
            else (float(budget_match.group(1)) if budget_match else float(vault_data.get("max_budget_limit") or 0) or None)
        )
        resolved_pay_mode = (
            payment_mode
            or ("WALLET_AUTO_DEBIT" if resolved_auto_debit else vault_data.get("default_payment_mode") or "UPI_APPROVAL")
        ).upper()
        resolved_confirm_only = (
            bool(confirm_berths_only)
            if confirm_berths_only is not None
            else bool(vault_data.get("confirm_berths_only", True))
        )

        # 6. Completeness validation BEFORE locking schedule
        missing: List[str] = []
        if not orig_obj:
            missing.append("origin_station")
        if not dest_obj:
            missing.append("destination_station")
        if not resolved_date:
            missing.append("journey_date")
        if not resolved_class:
            missing.append("travel_class")
        if not resolved_pax:
            missing.append("passenger_profile")
        else:
            for idx, p in enumerate(resolved_pax, start=1):
                if not p.get("name") or not p.get("age") or not p.get("gender"):
                    missing.append(f"passenger_{idx}_age_or_gender")
        if resolved_pay_mode not in ("UPI_APPROVAL", "WALLET_AUTO_DEBIT"):
            missing.append("payment_mode")
        if resolved_pay_mode == "WALLET_AUTO_DEBIT" and (not resolved_budget or resolved_budget <= 0):
            missing.append("max_budget_limit")

        job = RailwayBookingJob(
            booking_id=f"rail_{uuid.uuid4().hex[:8]}",
            command=clean_cmd or f"Book {resolved_quota} {resolved_class or ''} from {origin} to {destination}",
            origin_code=orig_obj["code"] if orig_obj else "",
            origin_name=orig_obj["name"] if orig_obj else "",
            destination_code=dest_obj["code"] if dest_obj else "",
            destination_name=dest_obj["name"] if dest_obj else "",
            journey_date=resolved_date or "",
            quota=resolved_quota,
            travel_class=resolved_class or "",
            preferred_trains=trains_mentioned,
            passengers=resolved_pax,
            payment_mode=resolved_pay_mode,
            auto_debit=resolved_auto_debit,
            max_budget_limit=resolved_budget,
            confirm_berths_only=resolved_confirm_only,
            execution_mode=(execution_mode or "sandbox_sim").strip().lower(),
            captcha_required=bool(require_captcha_handoff),
            user_email=user_email,
        )
        if class_note:
            job.notes.append(class_note)
        if llm_tag:
            job.notes.append(f"Planner LLM used: {llm_tag}")

        self._transition(
            job,
            "PARSED",
            detail=f"Extracted route {job.origin_code or '?'}->{job.destination_code or '?'}, date={job.journey_date or '?'}, class={job.travel_class or '?'}",
        )

        if missing:
            job.missing_fields = missing
            self._transition(
                job,
                "AWAITING_DETAILS",
                detail=f"Missing mandatory fields before locking Tatkal schedule: {', '.join(missing)}",
            )
        else:
            job.window_info = compute_tatkal_window(job.journey_date, job.travel_class)
            job.candidate_trains = _corridor_trains_for(
                job.origin_code, job.destination_code, preferred_trains=job.preferred_trains
            )
            if job.execution_mode == "assisted_live":
                job.assisted_handoff = self._build_live_handoff(job)
            self._transition(
                job,
                "SCHEDULED",
                detail=f"Scheduled for {job.window_info['execution_label']} (submit {job.window_info['submit_label']}, mode={job.execution_mode})",
            )

        with self._lock:
            self._jobs[job.booking_id] = job
            self._save()
        return job

    def complete_details(self, booking_id: str, patch: Dict[str, Any]) -> RailwayBookingJob:
        with self._lock:
            job = self._jobs.get(booking_id)
            if not job:
                raise KeyError(f"Railway booking '{booking_id}' not found.")

            if patch.get("origin"):
                st = _resolve_station(str(patch["origin"]))
                if st:
                    job.origin_code, job.origin_name = st["code"], st["name"]
            if patch.get("destination"):
                st = _resolve_station(str(patch["destination"]))
                if st:
                    job.destination_code, job.destination_name = st["code"], st["name"]
            if patch.get("journey_date"):
                d = _resolve_journey_date(str(patch["journey_date"]), explicit_date=str(patch["journey_date"]))
                if d:
                    job.journey_date = d
            if patch.get("travel_class"):
                cls = str(patch["travel_class"]).strip().upper()
                if cls not in ALL_CLASSES:
                    raise ValueError(f"Unsupported travel class '{cls}'.")
                job.travel_class = cls
            if isinstance(patch.get("passengers"), list) and patch["passengers"]:
                job.passengers = patch["passengers"]
            if patch.get("payment_mode"):
                job.payment_mode = str(patch["payment_mode"]).strip().upper()
            if "auto_debit" in patch and patch["auto_debit"] is not None:
                job.auto_debit = bool(patch["auto_debit"])
            if "max_budget_limit" in patch and patch["max_budget_limit"] is not None:
                job.max_budget_limit = float(patch["max_budget_limit"])

            # Re-validate
            missing: List[str] = []
            if not job.origin_code:
                missing.append("origin_station")
            if not job.destination_code:
                missing.append("destination_station")
            if not job.journey_date:
                missing.append("journey_date")
            if not job.travel_class:
                missing.append("travel_class")
            if not job.passengers or any(not p.get("name") or not p.get("age") or not p.get("gender") for p in job.passengers):
                missing.append("passenger_profile")
            if job.payment_mode == "WALLET_AUTO_DEBIT" and (not job.max_budget_limit or job.max_budget_limit <= 0):
                missing.append("max_budget_limit")

            job.missing_fields = missing
            if not missing:
                job.window_info = compute_tatkal_window(job.journey_date, job.travel_class)
                job.candidate_trains = _corridor_trains_for(
                    job.origin_code, job.destination_code, preferred_trains=job.preferred_trains
                )
                self._transition(
                    job,
                    "SCHEDULED",
                    detail=f"All missing details completed; locked Tatkal window {job.window_info['execution_label']}",
                )
            self._save()
            return job

    def pre_warm(self, booking_id: str) -> RailwayBookingJob:
        """T-15 min / 09:59:45 AM pre-warm: verify vault readiness, availability, and wallet cap."""
        with self._lock:
            job = self._jobs.get(booking_id)
            if not job:
                raise KeyError(f"Railway booking '{booking_id}' not found.")
            if job.status in ("AWAITING_DETAILS", "CANCELLED", "CONFIRMED"):
                raise ValueError(f"Cannot pre-warm booking in state '{job.status}'.")

            vault_data = self.vault.get()
            if not job.candidate_trains:
                job.candidate_trains = _corridor_trains_for(
                    job.origin_code, job.destination_code, preferred_trains=job.preferred_trains
                )

            if job.payment_mode == "WALLET_AUTO_DEBIT" and job.auto_debit:
                bal = float(vault_data.get("wallet_balance", 0.0))
                if bal <= 0:
                    raise ValueError("Insufficient wallet balance for WALLET_AUTO_DEBIT.")

            self._transition(
                job,
                "PRE_WARMED",
                detail=(
                    f"Session verified; {len(job.candidate_trains)} train(s) probed on "
                    f"{job.origin_code}->{job.destination_code}."
                ),
            )
            self._save()
            return job

    def _pick_train_with_fallback(self, job: RailwayBookingJob, surge_multiplier: float = 1.0) -> Tuple[Dict[str, Any], float]:
        """Selects primary train or switches immediately to secondary train if primary drops to REGRET or TQWL > 10."""
        if not job.candidate_trains:
            job.candidate_trains = _corridor_trains_for(
                job.origin_code, job.destination_code, preferred_trains=job.preferred_trains
            )

        pax_count = max(1, len(job.passengers))
        chosen: Optional[Dict[str, Any]] = None
        for idx, train in enumerate(job.candidate_trains):
            avail = train.get("availability") or {"status": "CNF", "seats": 10, "waitlist": 0}
            st = str(avail.get("status") or "CNF").upper()
            wl = int(avail.get("waitlist") or 0)
            is_unusable = st == "REGRET" or (st.startswith("TQWL") and wl > 10) or (st == "WL" and wl > 10)
            if is_unusable:
                job.notes.append(
                    f"Primary train {train['train_no']} ({train['train_name']}) dropped to {st}"
                    f"{f' {wl}' if wl else ''}; evaluating secondary route option."
                )
                continue
            chosen = train
            if idx > 0:
                job.notes.append(
                    f"Fallback routing active: switched to {train['train_no']} ({train['train_name']})."
                )
            break

        if not chosen:
            raise RuntimeError(
                "All candidate trains on route dropped to REGRET or TQWL > 10."
            )

        fares = chosen.get("base_fares") or {}
        per_pax = float(fares.get(job.travel_class) or fares.get("3A") or 950.0)
        tatkal_charge = round(per_pax * pax_count * max(1.0, surge_multiplier), 2)
        return chosen, tatkal_charge

    def execute_booking_window(
        self,
        booking_id: str,
        surge_multiplier: float = 1.0,
        skip_captcha_handoff: Optional[bool] = None,
    ) -> RailwayBookingJob:
        """Executor phase: selects train (with fallback routing), fills manifest, pauses for human CAPTCHA or payment governance."""
        with self._lock:
            job = self._jobs.get(booking_id)
            if not job:
                raise KeyError(f"Railway booking '{booking_id}' not found.")
            if job.status == "AWAITING_DETAILS":
                raise ValueError("Cannot execute while mandatory details are missing.")
            if job.status == "SCHEDULED":
                job.updated_at = _iso_utc()
                self._transition(job, "PRE_WARMED", detail="Auto pre-warmed at execution window.")

            try:
                chosen, exact_fare = self._pick_train_with_fallback(job, surge_multiplier=surge_multiplier)
            except RuntimeError as err:
                job.error = str(err)
                self._transition(job, "FAILED", detail=str(err))
                self._save()
                return job

            job.selected_train = {
                "train_no": chosen["train_no"],
                "train_name": chosen["train_name"],
                "departure": chosen.get("departure"),
                "arrival": chosen.get("arrival"),
                "availability": chosen.get("availability"),
                "exact_fare": exact_fare,
            }

            self._transition(
                job,
                "FORM_FILLED",
                detail=(
                    f"Selected {chosen['train_no']} ({chosen['train_name']}), "
                    f"auto-filled {len(job.passengers)} passenger(s), confirm_berths_only={job.confirm_berths_only}."
                ),
            )

            need_captcha = job.captcha_required if skip_captcha_handoff is None else (not skip_captcha_handoff)
            if need_captcha and not job.captcha_completed:
                self._transition(
                    job,
                    "CAPTCHA_HANDOFF",
                    detail="Paused at CAPTCHA verification screen for human completion (automated solving prohibited).",
                )
                self._save()
                return job

            self._enter_payment_governance(job, exact_fare)
            self._save()
            return job

    def complete_captcha_handoff(self, booking_id: str) -> RailwayBookingJob:
        """Called ONLY after the human user directly completes the CAPTCHA in the visible interface."""
        with self._lock:
            job = self._jobs.get(booking_id)
            if not job:
                raise KeyError(f"Railway booking '{booking_id}' not found.")
            if job.status != "CAPTCHA_HANDOFF":
                raise ValueError(f"Booking '{booking_id}' is not awaiting human CAPTCHA handoff (status={job.status}).")

            job.captcha_completed = True
            exact_fare = float((job.selected_train or {}).get("exact_fare") or 0.0)
            self._enter_payment_governance(job, exact_fare)
            self._save()
            return job

    def _enter_payment_governance(self, job: RailwayBookingJob, exact_fare: float) -> None:
        """Critic phase: enforces Mode A (UPI HITL request <= 90s) vs Mode B (wallet cap <= max_budget_limit)."""
        train = job.selected_train or {}
        avail = train.get("availability") or {"status": "CNF", "seats": 10}
        berth_status = f"{avail.get('status', 'CNF')}"
        if avail.get("seats"):
            berth_status = f"CNF / {avail['seats']} available"

        # Mode B: Pre-authorized Wallet Auto-Debit
        if job.payment_mode == "WALLET_AUTO_DEBIT" and job.auto_debit:
            cap = job.max_budget_limit
            vault_data = self.vault.get()
            balance = float(vault_data.get("wallet_balance", 0.0))

            if cap is not None and exact_fare <= cap and balance >= exact_fare:
                # Critic passes -> debit simulated wallet and finalize PNR
                new_bal = round(balance - exact_fare, 2)
                self.vault.update({"wallet_balance": new_bal})
                job.payment_request = {
                    "mode": "WALLET_AUTO_DEBIT",
                    "train_no": train.get("train_no"),
                    "route": f"{job.origin_code} -> {job.destination_code}",
                    "travel_class": job.travel_class,
                    "berth_status": berth_status,
                    "exact_fare": exact_fare,
                    "max_budget_limit": cap,
                    "status": "DEBITED",
                }
                self._finalize_ticket(job, exact_fare)
                return

            # Critic abort auto-debit on budget cap overrun or insufficient balance -> Fall back to Mode A
            if cap is not None and exact_fare > cap:
                job.notes.append(
                    f"Critic aborted Wallet Auto-Debit: dynamic surge fare ₹{exact_fare} exceeds max_budget_limit ₹{cap}. Switched to Mode A (User UPI Approval Request)."
                )
            elif balance < exact_fare:
                job.notes.append(
                    f"Critic aborted Wallet Auto-Debit: wallet balance ₹{balance} < fare ₹{exact_fare}. Switched to Mode A (User UPI Approval Request)."
                )

        # Mode A: User Payment Request (90-second authorization window)
        now_ts = time.time()
        expires_at = now_ts + 90.0
        job.payment_request = {
            "mode": "UPI_APPROVAL",
            "train_no": train.get("train_no"),
            "train_name": train.get("train_name"),
            "route": f"{job.origin_name} ({job.origin_code}) -> {job.destination_name} ({job.destination_code})",
            "travel_class": job.travel_class,
            "berth_status": berth_status,
            "exact_fare": exact_fare,
            "upi_link": (
                f"upi://pay?pa=irctc-sandbox@upi&pn=IRCTC%20Tatkal&am={exact_fare:.2f}"
                f"&tn=DOTS-{job.booking_id}"
            ),
            "requested_at_ts": now_ts,
            "expires_at_ts": expires_at,
            "timeout_seconds": 90,
            "status": "PENDING",
        }
        self._transition(
            job,
            "PAYMENT_PENDING",
            detail=(
                f"Paused at payment gateway (Mode A): {train.get('train_no')} | "
                f"{job.origin_code}->{job.destination_code} | {job.travel_class} | {berth_status} | "
                f"Fare ₹{exact_fare:.2f} (90s HITL window)."
            ),
            actor="critic",
        )

    def _finalize_ticket(self, job: RailwayBookingJob, exact_fare: float) -> None:
        pnr = f"{random.randint(2, 8)}{random.randint(100000000, 999999999)}"
        job.pnr = pnr
        train = job.selected_train or {}
        coaches = {"1A": "H1", "2A": "A1", "3A": "B2", "3E": "M1", "CC": "C1", "EC": "E1", "SL": "S3", "2S": "D2"}
        coach = coaches.get(job.travel_class, "B1")
        seat_start = random.randint(1, 56)

        allocated = []
        for idx, p in enumerate(job.passengers):
            allocated.append(
                {
                    "name": p.get("name"),
                    "age": p.get("age"),
                    "gender": p.get("gender"),
                    "status": f"CNF/{coach}/{seat_start + idx}/{p.get('berth_preference', 'LB')}",
                }
            )

        job.ticket_summary = {
            "pnr": pnr,
            "train": f"{train.get('train_no')} {train.get('train_name')}",
            "route": f"{job.origin_name} ({job.origin_code}) -> {job.destination_name} ({job.destination_code})",
            "journey_date": job.journey_date,
            "departure": train.get("departure"),
            "arrival": train.get("arrival"),
            "class": job.travel_class,
            "quota": job.quota,
            "fare": exact_fare,
            "passengers": allocated,
            "issued_at": _iso_utc(),
        }
        self._transition(
            job,
            "CONFIRMED",
            detail=f"PNR {pnr} confirmed for ₹{exact_fare:.2f} ({job.origin_code}->{job.destination_code}).",
            actor="critic",
        )

    def authorize_payment(
        self,
        booking_id: str,
        approved: bool,
        now_ts: Optional[float] = None,
    ) -> RailwayBookingJob:
        """Resolves Mode A HITL payment confirmation (validating 90s authorization deadline)."""
        with self._lock:
            job = self._jobs.get(booking_id)
            if not job:
                raise KeyError(f"Railway booking '{booking_id}' not found.")
            if job.status != "PAYMENT_PENDING" or not job.payment_request:
                raise ValueError(f"Booking '{booking_id}' is not awaiting payment confirmation.")

            check_ts = now_ts if now_ts is not None else time.time()
            expires = float(job.payment_request.get("expires_at_ts") or 0.0)
            if not approved:
                job.payment_request["status"] = "REJECTED"
                job.error = "Payment declined by user."
                self._transition(job, "FAILED", detail="User rejected payment request.", actor="human")
                self._save()
                return job

            if expires and check_ts > expires:
                job.payment_request["status"] = "EXPIRED"
                job.error = "90-second UPI payment confirmation window expired."
                self._transition(job, "FAILED", detail="Payment window exceeded 90s timeout.", actor="critic")
                self._save()
                return job

            job.payment_request["status"] = "APPROVED"
            exact_fare = float(job.payment_request.get("exact_fare") or 0.0)
            self._finalize_ticket(job, exact_fare)
            self._save()
            return job

    def _build_live_handoff(self, job: RailwayBookingJob) -> Dict[str, Any]:
        vault_data = self.vault.get()
        pax_lines = "\n".join(
            f"{i}. {p.get('name')} | Age {p.get('age')} | {p.get('gender')} | Berth {p.get('berth_preference', 'LB')}"
            for i, p in enumerate(job.passengers or [], start=1)
        )
        copy_block = (
            f"From: {job.origin_name} ({job.origin_code})\n"
            f"To: {job.destination_name} ({job.destination_code})\n"
            f"Date: {job.journey_date} | Quota: {job.quota} | Class: {job.travel_class}\n"
            f"Confirm Berths Only: {job.confirm_berths_only}\n"
            f"Passengers:\n{pax_lines}\n"
            f"Contact: {vault_data.get('contact_phone') or 'N/A'} | UPI: {vault_data.get('upi_id') or 'N/A'}"
        )
        return {
            "irctc_portal_url": "https://www.irctc.co.in/nget/train-search",
            "seat_enquiry_url": "https://www.indianrail.gov.in/enquiry/SEAT/SeatAvailability.html",
            "ntes_live_url": "https://enquiry.indianrail.gov.in/mntes/",
            "origin_code": job.origin_code,
            "destination_code": job.destination_code,
            "journey_date": job.journey_date,
            "quota": job.quota,
            "travel_class": job.travel_class,
            "tatkal_window": job.window_info,
            "passengers": job.passengers,
            "contact_phone": vault_data.get("contact_phone") or "",
            "destination_address": vault_data.get("destination_address") or "",
            "upi_id": vault_data.get("upi_id") or "",
            "confirm_berths_only": job.confirm_berths_only,
            "max_budget_limit": job.max_budget_limit,
            "copy_block": copy_block,
            "compliance_note": (
                "Official consumer irctc.co.in requires manual user login, image CAPTCHA entry, and payment authorization. "
                "Open the official link below at your scheduled Tatkal window, paste the prepared manifest, and record your real PNR once paid."
            ),
        }

    def prepare_live_handoff(self, booking_id: str) -> RailwayBookingJob:
        """Prepares an official IRCTC live checkout handoff packet without touching CAPTCHA or anti-bot gates."""
        with self._lock:
            job = self._jobs.get(booking_id)
            if not job:
                raise KeyError(f"Railway booking '{booking_id}' not found.")
            if job.status == "AWAITING_DETAILS":
                raise ValueError("Complete missing mandatory details before live IRCTC handoff.")
            if not job.window_info:
                job.window_info = compute_tatkal_window(job.journey_date, job.travel_class)
            job.execution_mode = "assisted_live"
            job.assisted_handoff = self._build_live_handoff(job)
            self._transition(
                job,
                "LIVE_CHECKOUT_HANDOFF",
                detail=(
                    f"Prepared live IRCTC handoff packet for {job.origin_code}->{job.destination_code} "
                    f"({job.journey_date}, {job.travel_class}); awaiting manual checkout on irctc.co.in."
                ),
            )
            self._save()
            return job

    def confirm_real_pnr(
        self,
        booking_id: str,
        pnr: str,
        train_no: str = "",
        train_name: str = "",
        exact_fare: float = 0.0,
        berth_status: str = "CNF",
    ) -> RailwayBookingJob:
        """Records the real PNR generated on official IRCTC after user-completed live checkout."""
        clean_pnr = re.sub(r"[^A-Za-z0-9]", "", (pnr or "").strip())
        if not re.fullmatch(r"\d{10}", clean_pnr):
            raise ValueError("Official IRCTC PNR must be a 10-digit number.")
        with self._lock:
            job = self._jobs.get(booking_id)
            if not job:
                raise KeyError(f"Railway booking '{booking_id}' not found.")
            fare_val = round(max(0.0, float(exact_fare or 0.0)), 2)
            if job.max_budget_limit and fare_val > job.max_budget_limit:
                job.notes.append(
                    f"Real IRCTC fare ₹{fare_val:.2f} exceeded planned cap ₹{job.max_budget_limit:.2f}."
                )
            job.pnr = clean_pnr
            job.ticket_summary = {
                "source": "official_irctc_live",
                "pnr": clean_pnr,
                "train": f"{train_no or 'IRCTC'} {train_name}".strip(),
                "route": f"{job.origin_name} ({job.origin_code}) -> {job.destination_name} ({job.destination_code})",
                "journey_date": job.journey_date,
                "class": job.travel_class,
                "quota": job.quota,
                "fare": fare_val,
                "passengers": [
                    {
                        "name": p.get("name"),
                        "age": p.get("age"),
                        "gender": p.get("gender"),
                        "status": berth_status,
                    }
                    for p in (job.passengers or [])
                ],
                "issued_at": _iso_utc(),
            }
            self._transition(
                job,
                "CONFIRMED",
                detail=f"Recorded official IRCTC PNR {clean_pnr} (₹{fare_val:.2f}).",
                actor="human",
            )
            self._save()
            return job

    def cancel_booking(self, booking_id: str) -> RailwayBookingJob:
        with self._lock:
            job = self._jobs.get(booking_id)
            if not job:
                raise KeyError(f"Railway booking '{booking_id}' not found.")
            self._transition(job, "CANCELLED", detail="Booking job cancelled by user.", actor="human")
            self._save()
            return job


dots_railway_manager = DotsRailwayManager()
