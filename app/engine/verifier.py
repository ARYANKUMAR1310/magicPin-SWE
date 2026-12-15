"""Grounding, policy, taboo, and formatting guardrails for composed messages."""

import re
from typing import Any


_URL_PATTERN = re.compile(r"(https?://\S+|www\.\S+)", re.IGNORECASE)


def strip_urls(text: str) -> str:
    """Remove any URLs from outbound WhatsApp body (Meta/judge hard penalty)."""
    cleaned = _URL_PATTERN.sub("", text)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def contains_url(text: str) -> bool:
    """Return True if text contains a URL."""
    return bool(_URL_PATTERN.search(text))


def sanitize_taboos(text: str, category: dict[str, Any]) -> str:
    """Remove or soften category vocab_taboo phrases if accidentally introduced."""
    voice = category.get("voice") or {}
    taboos = voice.get("vocab_taboo") or voice.get("taboos") or []
    result = text
    for raw_taboo in taboos:
        phrase = raw_taboo.split("(")[0].strip()
        if not phrase:
            continue
        pattern = re.compile(re.escape(phrase), re.IGNORECASE)
        if pattern.search(result):
            result = pattern.sub("", result)
    return re.sub(r"\s{2,}", " ", result).strip()


def find_taboo_violations(text: str, category: dict[str, Any]) -> list[str]:
    """Return any category vocab_taboo phrases present in text."""
    voice = category.get("voice") or {}
    taboos = voice.get("vocab_taboo") or voice.get("taboos") or []
    lower = text.lower()
    hits = []
    for raw_taboo in taboos:
        phrase = raw_taboo.split("(")[0].strip().lower()
        if phrase and phrase in lower:
            hits.append(phrase)
    return hits


def resolve_salutation_name(merchant: dict[str, Any], category_slug: str) -> str:
    """Pick the most natural owner/merchant salutation name from MerchantContext."""
    identity = merchant.get("identity") or {}
    owner = (identity.get("owner_first_name") or "").strip()
    biz = (identity.get("name") or "team").strip()
    if owner:
        if category_slug == "dentists" and not owner.lower().startswith("dr"):
            return f"Dr. {owner}"
        return owner
    return biz


def prefers_hinglish(merchant: dict[str, Any], customer: dict[str, Any] | None = None) -> bool:
    """Return True if hi-en mix is appropriate based on customer or merchant language settings."""
    if customer is not None:
        lang_pref = str((customer.get("identity") or {}).get("language_pref", "")).lower()
        return "hi" in lang_pref
    langs = [str(x).lower() for x in ((merchant.get("identity") or {}).get("languages") or [])]
    return "hi" in langs


def check_customer_consent(customer: dict[str, Any] | None, trigger_kind: str = "") -> tuple[bool, str]:
    """Verify a customer has valid outreach consent and contactability."""
    if customer is None:
        return True, "merchant_facing"
    identity = customer.get("identity") or {}
    prefs = customer.get("preferences") or {}
    consent = customer.get("consent") or {}

    if identity.get("phone_redacted") is None and prefs.get("channel") == "none_recorded":
        return False, "no_contact_channel"
    if prefs.get("reminder_opt_in") is False:
        return False, "reminder_opt_in_false"
    if not consent.get("opted_in_at"):
        return False, "missing_opted_in_at"
    scopes = consent.get("scope") or []
    if not scopes:
        return False, "empty_consent_scope"
    if customer.get("state") == "churned" and trigger_kind not in {"winback_eligible", "customer_lapsed_hard"}:
        return False, "customer_churned"
    return True, "ok"


def validate_composed_output(
    body: str,
    category: dict[str, Any],
) -> tuple[bool, list[str]]:
    """Run hard safety checks on a composed message body."""
    issues: list[str] = []
    if not body or not body.strip():
        issues.append("empty_body")
    if contains_url(body):
        issues.append("contains_url")
    taboos = find_taboo_violations(body, category)
    if taboos:
        issues.append(f"taboo_terms:{','.join(taboos)}")
    return len(issues) == 0, issues
