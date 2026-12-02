import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from collections import defaultdict

SECRET_KEY = os.environ.get("SECRET_KEY")
if not SECRET_KEY:
    SECRET_KEY = secrets.token_urlsafe(32)
    print("[WARN] SECRET_KEY not set - sessions will reset on restart!")

TOKEN_TTL_HOURS = int(os.environ.get("TOKEN_TTL_HOURS", "168"))  # 7 days
PBKDF2_ITERATIONS = 200_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS, dklen=32)
    return salt.hex() + "$" + digest.hex()


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, digest_hex = stored.split("$")
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS, dklen=32)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def make_token(subject: str) -> str:
    payload = json.dumps({"sub": subject, "exp": int(time.time()) + TOKEN_TTL_HOURS * 3600})
    b64 = base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")
    sig = hmac.new(SECRET_KEY.encode(), b64.encode(), hashlib.sha256).hexdigest()
    return b64 + "." + sig


def verify_token(token: str):
    try:
        b64, sig = token.rsplit(".", 1)
        expected = hmac.new(SECRET_KEY.encode(), b64.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        padded = b64 + "=" * (-len(b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded))
        if payload["exp"] < time.time():
            return None
        return payload["sub"]
    except Exception:
        return None


_buckets = defaultdict(list)

def check_rate_limit(key: str, limit: int = 5, window_sec: int = 60) -> bool:
    now = time.time()
    _buckets[key] = [t for t in _buckets[key] if now - t < window_sec]
    if len(_buckets[key]) >= limit:
        return False
    _buckets[key].append(now)
    return True
