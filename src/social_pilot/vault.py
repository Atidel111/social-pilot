"""Encrypted owner-profile vault for provisioning auto-fill.

Stores the owner's phone, full address, password choice and *payment
metadata only* (brand/last4/expiry/cardholder) encrypted at rest with
AES-256-GCM. The key is derived (PBKDF2-HMAC-SHA256) from the
SOCIAL_PILOT_VAULT_PASSPHRASE environment variable, which is never stored,
logged or exported. SQLite holds ciphertext only; export/import never
include vault data; audit rows record events without values.

A full card number (PAN) or CVV is never accepted or stored anywhere:
payment checkpoints instruct the owner to type the card directly on the
platform/payment-provider page. PAN/CVV-like input is rejected.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import string
import time
from urllib.parse import urlparse

from .provisioning import CAPABILITIES, PLATFORMS, ProvisioningError

PASSPHRASE_ENV = "SOCIAL_PILOT_VAULT_PASSPHRASE"
_PBKDF2_ITERATIONS = 600_000
_E164 = re.compile(r"^\+[1-9]\d{7,14}$")
_PAN_LIKE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_FORBIDDEN_KEYS = re.compile(r"card[_-]?number|pan|cvv|cvc|security[_-]?code", re.I)
_SYMBOLS = "!@#$%^&*()-_=+[]{};:,.?"
_BRANDS = {"visa", "mastercard", "amex", "discover", "other"}


class VaultError(ProvisioningError):
    pass


def reject_card_secrets(value: object, path: str = "vault") -> None:
    """Reject PAN/CVV-like input anywhere in a payload (API/dashboard/import)."""
    if isinstance(value, dict):
        for key, item in value.items():
            if _FORBIDDEN_KEYS.search(str(key)) and str(key) not in {"cardholder_name"}:
                raise VaultError(
                    f"{path}.{key}: full card numbers and CVV are never stored; "
                    "enter the card directly on the platform/payment page")
            reject_card_secrets(item, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for item in value:
            reject_card_secrets(item, path)
    elif isinstance(value, str):
        digits = re.sub(r"\D", "", value)
        if _PAN_LIKE.search(value) and 13 <= len(digits) <= 19:
            raise VaultError(
                f"{path}: that looks like a full card number; it is never stored. "
                "Keep only brand + last 4 digits here and type the card on the "
                "platform/payment page")


def _text(value: object, limit: int, field: str, *, required: bool = False) -> str:
    text = str(value or "").strip()
    if required and not text:
        raise VaultError(f"{field} is required")
    if len(text) > limit or any(ord(c) < 32 for c in text):
        raise VaultError(f"{field} must be at most {limit} printable characters")
    return text


def validate_profile(data: object) -> dict:
    """Validate/normalize an owner profile (no card secrets allowed)."""
    if not isinstance(data, dict):
        raise VaultError("vault profile must be an object")
    reject_card_secrets(data)
    phone = _text(data.get("phone"), 16, "phone")
    if phone and not _E164.fullmatch(phone):
        raise VaultError("phone must be E.164, e.g. +21612345678")
    raw_address = data.get("address") or {}
    if not isinstance(raw_address, dict):
        raise VaultError("address must be an object")
    address = {
        "full_name": _text(raw_address.get("full_name"), 120, "address.full_name"),
        "street": _text(raw_address.get("street"), 200, "address.street"),
        "city": _text(raw_address.get("city"), 100, "address.city"),
        "region": _text(raw_address.get("region"), 100, "address.region"),
        "postal_code": _text(raw_address.get("postal_code"), 20, "address.postal_code"),
        "country": _text(raw_address.get("country"), 2, "address.country").upper(),
    }
    if address["country"] and not re.fullmatch(r"[A-Z]{2}", address["country"]):
        raise VaultError("address.country must be a 2-letter ISO code")
    raw_policy = data.get("password_policy") or {}
    if not isinstance(raw_policy, dict):
        raise VaultError("password_policy must be an object")
    mode = str(raw_policy.get("mode", "generate"))
    if mode not in {"generate", "user"}:
        raise VaultError("password_policy.mode must be generate or user")
    try:
        length = int(raw_policy.get("length", 20))
    except (TypeError, ValueError):
        raise VaultError("password_policy.length must be an integer") from None
    if not 12 <= length <= 64:
        raise VaultError("password_policy.length must be 12-64")
    policy = {"mode": mode, "length": length,
              "symbols": bool(raw_policy.get("symbols", True))}
    user_password = str(data.get("user_password") or "")
    if mode == "user" and user_password and len(user_password) < 12:
        raise VaultError("user password must be at least 12 characters")
    if len(user_password) > 256:
        raise VaultError("user password is too long")
    raw_payment = data.get("payment") or {}
    if not isinstance(raw_payment, dict):
        raise VaultError("payment must be an object")
    brand = str(raw_payment.get("brand", "")).strip().lower()
    if brand and brand not in _BRANDS:
        raise VaultError(f"payment.brand must be one of {sorted(_BRANDS)}")
    last4 = _text(raw_payment.get("last4"), 4, "payment.last4")
    if last4 and not re.fullmatch(r"\d{4}", last4):
        raise VaultError("payment.last4 must be exactly the last 4 digits")
    try:
        exp_month = int(raw_payment.get("exp_month") or 0)
        exp_year = int(raw_payment.get("exp_year") or 0)
    except (TypeError, ValueError):
        raise VaultError("payment expiry must be numeric month/year") from None
    if exp_month and not 1 <= exp_month <= 12:
        raise VaultError("payment.exp_month must be 1-12")
    if exp_year and not 2024 <= exp_year <= 2100:
        raise VaultError("payment.exp_year is implausible")
    if bool(exp_month) != bool(exp_year):
        raise VaultError("payment expiry needs both month and year")
    payment = {"brand": brand, "last4": last4, "exp_month": exp_month,
               "exp_year": exp_year,
               "cardholder_name": _text(raw_payment.get("cardholder_name"), 120,
                                        "payment.cardholder_name"),
               "billing_same_as_address": bool(raw_payment.get("billing_same_as_address", True))}
    return {"phone": phone, "address": address, "password_policy": policy,
            "user_password": user_password, "payment": payment}


def generate_password(length: int = 20, *, symbols: bool = True) -> str:
    pools = [string.ascii_lowercase, string.ascii_uppercase, string.digits]
    if symbols:
        pools.append(_SYMBOLS)
    chars = [secrets.choice(pool) for pool in pools]
    alphabet = "".join(pools)
    chars += [secrets.choice(alphabet) for _ in range(length - len(chars))]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def official_domains(platform: str) -> tuple[str, ...]:
    """Signup host plus its registrable parent (e.g. accounts.google.com -> google.com)."""
    if platform not in PLATFORMS:
        raise VaultError(f"unknown platform: {platform}")
    host = (urlparse(CAPABILITIES[platform]["signup_url"]).hostname or "").lower()
    parts = host.split(".")
    domains = {host}
    if len(parts) > 2:
        domains.add(".".join(parts[-2:]))
    # Google-account platforms authenticate on accounts.google.com.
    if domains & {"youtube.com", "google.com"}:
        domains.add("google.com")
    if platform in {"facebook", "instagram", "threads"}:
        domains |= {"facebook.com", "instagram.com", "meta.com", "threads.com", "threads.net"}
    return tuple(sorted(domains))


def url_allowed_for_fill(platform: str, url: str) -> bool:
    parsed = urlparse(url or "")
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    return any(host == d or host.endswith("." + d) for d in official_domains(platform))


def masked_profile(profile: dict) -> dict:
    """Dashboard-safe view: no password, phone/address partially masked."""
    phone = profile.get("phone", "")
    address = profile.get("address") or {}
    payment = profile.get("payment") or {}
    return {
        "configured": bool(phone or address.get("full_name")),
        "phone_masked": (phone[:4] + "•••" + phone[-2:]) if len(phone) > 6 else ("•••" if phone else ""),
        "address": {k: (v[:1] + "•••" if v else "") for k, v in address.items()},
        "password_policy": profile.get("password_policy") or {},
        "user_password_set": bool(profile.get("user_password")),
        "payment": {"brand": payment.get("brand", ""), "last4": payment.get("last4", ""),
                    "exp_month": payment.get("exp_month", 0), "exp_year": payment.get("exp_year", 0),
                    "cardholder_set": bool(payment.get("cardholder_name"))},
        "platform_passwords": sorted((profile.get("platform_passwords") or {}).keys()),
    }


class OwnerVault:
    """Encrypted owner profile; key cached in memory only while unlocked."""

    def __init__(self, queue, passphrase: str | None = None):
        self.q = queue
        self._passphrase = passphrase  # explicit override for tests/CLI embedding
        self._key: bytes | None = None
        self._profile: dict | None = None
        self._attempts: list[float] = []

    # -- crypto -----------------------------------------------------------
    def _passphrase_value(self) -> str:
        value = self._passphrase if self._passphrase is not None else os.environ.get(PASSPHRASE_ENV, "")
        if not value:
            raise VaultError(f"set {PASSPHRASE_ENV} in the environment to use the vault; "
                             "it is never stored")
        if len(value) < 12:
            raise VaultError(f"{PASSPHRASE_ENV} must be at least 12 characters")
        return value

    @staticmethod
    def _derive(passphrase: str, salt: bytes) -> bytes:
        try:
            from cryptography.hazmat.primitives import hashes
            from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
        except ImportError:
            raise VaultError("the 'cryptography' package is required for the vault; "
                             "install social-pilot with its dependencies") from None
        return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                          iterations=_PBKDF2_ITERATIONS).derive(passphrase.encode())

    @staticmethod
    def _aesgcm(key: bytes):
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        except ImportError:
            raise VaultError("the 'cryptography' package is required for the vault") from None
        return AESGCM(key)

    def _row(self):
        with self.q.connect() as db:
            return db.execute("SELECT salt,ciphertext,updated_at FROM owner_vault WHERE id=1").fetchone()

    def _audit(self, event: str, platform: str = "") -> None:
        with self.q.connect() as db:
            db.execute("INSERT INTO provisioning_audit(platform,event,detail) VALUES(?,?,?)",
                       (platform or "vault", event[:80], "{}"))

    # -- lifecycle ----------------------------------------------------------
    def status(self) -> dict:
        row = self._row()
        return {"configured": row is not None, "unlocked": self._profile is not None,
                "passphrase_env_set": bool(self._passphrase or os.environ.get(PASSPHRASE_ENV)),
                "updated_at": row["updated_at"] if row else None,
                "profile": masked_profile(self._profile) if self._profile else None}

    def unlock(self) -> dict:
        row = self._row()
        if row is None:
            raise VaultError("vault is not configured yet; save a profile first")
        salt = base64.b64decode(row["salt"])
        key = self._derive(self._passphrase_value(), salt)
        blob = base64.b64decode(row["ciphertext"])
        try:
            plaintext = self._aesgcm(key).decrypt(blob[:12], blob[12:], b"social-pilot-vault-v1")
        except Exception:
            self._key = self._profile = None
            raise VaultError("cannot unlock vault: wrong passphrase or corrupted data") from None
        self._key = key
        self._profile = json.loads(plaintext.decode())
        self._audit("vault_unlocked")
        return self.status()

    def lock(self) -> dict:
        self._key = None
        self._profile = None
        self._audit("vault_locked")
        return self.status()

    def _save(self, profile: dict) -> None:
        row = self._row()
        salt = base64.b64decode(row["salt"]) if row else os.urandom(16)
        key = self._derive(self._passphrase_value(), salt)
        nonce = os.urandom(12)
        ciphertext = nonce + self._aesgcm(key).encrypt(
            nonce, json.dumps(profile, ensure_ascii=False).encode(), b"social-pilot-vault-v1")
        with self.q.connect() as db:
            db.execute(
                "INSERT INTO owner_vault(id,salt,ciphertext,updated_at) VALUES(1,?,?,CURRENT_TIMESTAMP) "
                "ON CONFLICT(id) DO UPDATE SET salt=excluded.salt,ciphertext=excluded.ciphertext,"
                "updated_at=CURRENT_TIMESTAMP",
                (base64.b64encode(salt).decode(), base64.b64encode(ciphertext).decode()))
        self._key, self._profile = key, profile

    def save_profile(self, data: object) -> dict:
        profile = validate_profile(data)
        existing = {}
        if self._row() is not None:
            if self._profile is None:
                self.unlock()  # wrong passphrase fails closed before overwrite
            existing = self._profile or {}
        if profile["password_policy"]["mode"] == "user" and not profile["user_password"]:
            profile["user_password"] = existing.get("user_password", "")
            if not profile["user_password"]:
                raise VaultError("user password mode needs a password (stored encrypted only)")
        profile["platform_passwords"] = existing.get("platform_passwords", {})
        self._save(profile)
        self._audit("vault_profile_saved")
        return self.status()

    def _require_unlocked(self) -> dict:
        if self._profile is None:
            self.unlock()
        assert self._profile is not None
        return self._profile

    def _rate_limit(self) -> None:
        now = time.monotonic()
        self._attempts = [t for t in self._attempts if now - t < 60]
        if len(self._attempts) >= 10:
            raise VaultError("too many reveal/fill attempts; wait a minute")
        self._attempts.append(now)

    # -- passwords ------------------------------------------------------------
    def password_for(self, platform: str, *, regenerate: bool = False) -> str:
        if platform not in PLATFORMS:
            raise VaultError(f"unknown platform: {platform}")
        profile = self._require_unlocked()
        policy = profile["password_policy"]
        if policy["mode"] == "user":
            return profile["user_password"]
        passwords = profile.setdefault("platform_passwords", {})
        if regenerate or platform not in passwords:
            candidate = generate_password(policy["length"], symbols=policy["symbols"])
            while candidate in passwords.values():  # unique per platform
                candidate = generate_password(policy["length"], symbols=policy["symbols"])
            passwords[platform] = candidate
            self._save(profile)
            self._audit("vault_password_generated", platform)
        return passwords[platform]

    def reveal(self, platform: str, *, confirm: bool) -> dict:
        if not confirm:
            raise VaultError("explicit confirmation is required to reveal a password")
        self._rate_limit()
        password = self.password_for(platform)
        self._audit("vault_password_revealed", platform)
        return {"platform": platform, "password": password, "auto_hide_seconds": 30}

    # -- auto-fill ---------------------------------------------------------------
    def fill_values(self, platform: str, url: str, *, confirm: bool) -> dict:
        """Transient values for one confirmed fill on the official domain only."""
        if not confirm:
            raise VaultError("explicit operator confirmation is required before auto-fill")
        if not url_allowed_for_fill(platform, url):
            raise VaultError(f"refusing to fill secrets on non-official URL for {platform}")
        self._rate_limit()
        profile = self._require_unlocked()
        address = profile["address"]
        values = {"password": self.password_for(platform), "phone": profile["phone"],
                  "full_name": address["full_name"], "street": address["street"],
                  "city": address["city"], "region": address["region"],
                  "postal_code": address["postal_code"], "country": address["country"]}
        self._audit("vault_fill_confirmed", platform)
        return {k: v for k, v in values.items() if v}

    def payment_checkpoint(self) -> dict:
        profile = self._require_unlocked()
        payment = profile["payment"]
        return {"brand": payment["brand"], "last4": payment["last4"],
                "exp_month": payment["exp_month"], "exp_year": payment["exp_year"],
                "instruction_en": "Enter the full card number and CVV yourself directly on "
                                  "the platform/payment-provider page. Social Pilot never "
                                  "stores or fills them.",
                "instruction_ar": "أدخل رقم البطاقة الكامل وCVV بنفسك مباشرة في صفحة "
                                  "المنصة/مزود الدفع. لا تحفظهما Social Pilot ولا تملأهما أبدًا."}
