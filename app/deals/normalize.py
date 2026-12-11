"""Normalization used to match people on calls to payers in Airtable."""

import re
import unicodedata
from difflib import SequenceMatcher

# Personal email providers: a shared domain here says nothing about being the same company.
FREE_MAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk", "hotmail.com", "outlook.com", "live.com",
    "msn.com", "icloud.com", "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com", "gmx.com",
    "gmx.de", "mail.com", "zoho.com", "yandex.com", "web.de",
}

PHONE_RE = re.compile(r"(?<![\w/])\+?\d[\d\s().-]{8,}\d(?![\w/])")


def normalize_email(email: str | None) -> str | None:
    """Lowercase, drop +tags, and ignore dots in Gmail addresses: J.Doe+promo@Gmail.com -> jdoe@gmail.com."""
    if not email or "@" not in email:
        return None
    local, _, domain = email.strip().lower().rpartition("@")
    local = local.split("+", 1)[0]
    if domain in {"gmail.com", "googlemail.com"}:
        local, domain = local.replace(".", ""), "gmail.com"
    return f"{local}@{domain}" if local and domain else None


def email_domain(email: str | None) -> str | None:
    return email.rsplit("@", 1)[-1].lower() if email and "@" in email else None


def is_free_mail(domain: str | None) -> bool:
    return domain in FREE_MAIL_DOMAINS


def normalize_phone(phone: str | None) -> str | None:
    """Compare phones by their last 10 digits so +1 (555) 010-2030 equals 555.010.2030."""
    if not phone:
        return None
    digits = re.sub(r"\D", "", phone)
    return digits[-10:] if len(digits) >= 10 else None


def extract_phones(text: str | None) -> list[str]:
    """Normalized phone numbers found in free text, such as a calendar invite description."""
    if not text:
        return []
    found = []
    for match in PHONE_RE.findall(text):
        phone = normalize_phone(match)
        if phone and phone not in found:
            found.append(phone)
    return found


def _normalize_name(name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    tokens = re.findall(r"[a-z]+", ascii_name.lower())
    return " ".join(sorted(tokens))


def name_similarity(a: str | None, b: str | None) -> float:
    """0..1 similarity, insensitive to case, accents, punctuation and word order."""
    if not a or not b:
        return 0.0
    na, nb = _normalize_name(a), _normalize_name(b)
    if not na or not nb:
        return 0.0
    return SequenceMatcher(None, na, nb).ratio()
