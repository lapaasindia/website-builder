import secrets
import time
from typing import Optional

from app.config import OTP_TTL_SECONDS, SESSION_TTL_SECONDS


def generate_otp() -> str:
    return f"{secrets.randbelow(1000000):06d}"


def now_ts() -> int:
    return int(time.time())


def ts_to_sqlite(ts: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ts))


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def normalize_phone(phone: str) -> str:
    phone = (phone or "").strip()
    allowed = []
    for ch in phone:
        if ch.isdigit():
            allowed.append(ch)
        if ch == "+" and not allowed:
            allowed.append(ch)
    normalized = "".join(allowed)
    if normalized.startswith("0") and len(normalized) > 10:
        normalized = normalized.lstrip("0")
    return normalized


def otp_expires_at_sqlite() -> str:
    return ts_to_sqlite(now_ts() + OTP_TTL_SECONDS)


def session_expires_at_sqlite() -> str:
    return ts_to_sqlite(now_ts() + SESSION_TTL_SECONDS)


import calendar

def is_sqlite_time_expired(expires_at: str) -> bool:
    try:
        # Expects UTC timestamps formatted as "%Y-%m-%d %H:%M:%S"
        exp = time.strptime(expires_at, "%Y-%m-%d %H:%M:%S")
        # Treat struct_time as UTC
        return calendar.timegm(exp) < time.time()
    except Exception:
        return True

