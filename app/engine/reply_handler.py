"""Stateful multi-turn reply handler covering auto-replies, opt-outs, intent transitions, and curveballs."""

from __future__ import annotations

import re
from typing import Any

from app.engine.verifier import resolve_salutation_name, sanitize_taboos, strip_urls
from app.store import ContextStore


_AUTO_REPLY_PATTERNS = (
    "thank you for contacting",
    "thanks for contacting",
    "thanks for reaching out",
    "thank you for reaching out",
    "our team will respond",
    "will get back to you",
    "automated assistant",
    "automated reply",
    "auto-reply",
    "out of office",
    "currently unavailable",
    "away from",
    "baatein aur sujhaav",
    "hamari team tak",
    "shukriya",
)

_HOSTILE_OR_OPTOUT_PATTERNS = (
    "stop messaging",
    "stop sending",
    "stop texting",
    "unsubscribe",
    "opt out",
    "opt-out",
    "not interested",
    "leave me alone",
    "useless spam",
    "this is spam",
    "stop this",
    "bothering me",
    "don't message",
    "dont message",
    "mat bhejo",
    "band karo",
)

_INTENT_COMMIT_PATTERNS = (
    "let's do it",
    "lets do it",
    "go ahead",
    "yes please",
    "yes,",
    "yes.",
    "what's next",
    "whats next",
    "i want to join",
    "judna hai",
    "judrna hai",
    "confirm",
    "send it",
    "send me",
    "draft it",
    "kar do",
    "haan",
    "sounds good",
    "count me in",
    "ok let's",
    "ok lets",
    "do it",
)

_WAIT_BUSY_PATTERNS = (
    "busy right now",
    "later",
    "call me later",
    "message later",
    "tomorrow",
    "next week",
    "baad mein",
    "in a meeting",
    "with a patient",
    "with a client",
)

_OUT_OF_SCOPE_PATTERNS = (
    "gst",
    "income tax",
    "itr",
    "tax filing",
    "bank loan",
    "passport",
    "aadhaar",
    "aadhar",
    "cricket score",
    "stock market",
    "mutual fund",
)

_OBJECTION_PATTERNS = (
    "too expensive",
    "expensive",
    "no budget",
    "discount hurts",
    "don't like discounts",
    "dont like discounts",
    "already have",
    "not sure it works",
)


def _matches_any(text_lower: str, patterns: tuple[str, ...]) -> bool:
    return any(p in text_lower for p in patterns)


def _is_exact_affirmative(text_lower: str) -> bool:
    cleaned = re.sub(r"[^a-z0-9\s]", "", text_lower).strip()
    return cleaned in {"yes", "y", "ok", "okay", "sure", "yep", "haan", "ha", "confirm", "1", "2"}


def _ensure_non_repetitive(body: str, prev_bot_bodies: list[str], fallback_suffix: str) -> str:
    if body not in prev_bot_bodies:
        return body
    candidate = f"{body} ({fallback_suffix})"
    if candidate not in prev_bot_bodies:
        return candidate
    return f"{body} [Update #{len(prev_bot_bodies) + 1}]"


def handle_reply(
    store: ContextStore,
    *,
    conversation_id: str,
    merchant_id: str | None,
    customer_id: str | None,
    from_role: str,
    message: str,
    received_at: str,
    turn_number: int,
) -> dict[str, Any]:
    """Handle an incoming merchant/customer reply synchronously with deterministic state transitions."""
    conv = store.get_conversation(conversation_id) or {}
    effective_merchant_id = merchant_id or conv.get("merchant_id")
    effective_customer_id = customer_id or conv.get("customer_id")
    trigger_id = conv.get("trigger_id")
    prev_turns = conv.get("turns") or []
    prev_bot_bodies = [t.get("body", "") for t in prev_turns if t.get("from") != from_role and t.get("body")]
    prev_incoming = [t.get("body", "") for t in prev_turns if t.get("from") == from_role and t.get("body")]

    merch_rec = store.get_latest("merchant", effective_merchant_id) if effective_merchant_id else None
    merchant = (merch_rec or {}).get("payload") or {}
    cat_slug = str(merchant.get("category_slug") or "general")
    cat_rec = store.get_latest("category", cat_slug) if cat_slug != "general" else None
    category = (cat_rec or {}).get("payload") or {}
    trg_rec = store.get_latest("trigger", trigger_id) if trigger_id else None
    trigger = (trg_rec or {}).get("payload") or {}

    salutation = resolve_salutation_name(merchant, cat_slug) if merchant else "there"
    biz_name = str((merchant.get("identity") or {}).get("name") or "your business")
    locality = str((merchant.get("identity") or {}).get("locality") or "")
    offers = [o.get("title") for o in (merchant.get("offers") or []) if o.get("status") == "active" and o.get("title")]
    active_offer = offers[0] if offers else None
    if not active_offer and category.get("offer_catalog"):
        active_offer = category["offer_catalog"][0].get("title")
    digest = category.get("digest") or []
    top_digest = digest[0] if digest else {}

    # Record incoming turn
    store.create_or_update_conversation(
        conversation_id=conversation_id,
        merchant_id=effective_merchant_id,
        customer_id=effective_customer_id,
        trigger_id=trigger_id,
        send_as=conv.get("send_as") or "vera",
        turn={"from": from_role, "body": message, "ts": received_at, "turn_number": turn_number},
    )

    msg_lower = message.lower().strip()

    # 1. Hostile / explicit opt-out -> end immediately & suppress merchant
    if _matches_any(msg_lower, _HOSTILE_OR_OPTOUT_PATTERNS):
        if effective_merchant_id:
            store.mark_merchant_opt_out(effective_merchant_id, f"opt_out:{conversation_id}")
        store.create_or_update_conversation(
            conversation_id=conversation_id,
            merchant_id=effective_merchant_id,
            customer_id=effective_customer_id,
            trigger_id=trigger_id,
            send_as=conv.get("send_as") or "vera",
            status="ended",
        )
        return {
            "action": "end",
            "rationale": "Merchant expressed explicit opt-out or hostility; closing conversation and suppressing future outreach.",
        }

    # 2. Auto-reply detection (canned phrase OR verbatim repeat of incoming message)
    is_auto = _matches_any(msg_lower, _AUTO_REPLY_PATTERNS) or (
        message.strip() in prev_incoming and len(message.strip()) > 20
    )
    if is_auto:
        hit_count = store.record_auto_reply_hit(conversation_id, effective_merchant_id, message)
        if hit_count <= 1:
            body = "Looks like an automated reply — when the owner sees this, just reply YES and I will handle the next step."
            body = _ensure_non_repetitive(body, prev_bot_bodies, "awaiting owner reply")
            store.create_or_update_conversation(
                conversation_id=conversation_id,
                merchant_id=effective_merchant_id,
                customer_id=effective_customer_id,
                trigger_id=trigger_id,
                send_as=conv.get("send_as") or "vera",
                turn={"from": "vera", "body": body, "ts": received_at},
            )
            return {
                "action": "send",
                "body": body,
                "cta": "binary_yes_no",
                "rationale": "Detected canned WhatsApp auto-reply on first occurrence; flagging once for the owner.",
            }
        if hit_count == 2:
            store.create_or_update_conversation(
                conversation_id=conversation_id,
                merchant_id=effective_merchant_id,
                customer_id=effective_customer_id,
                trigger_id=trigger_id,
                send_as=conv.get("send_as") or "vera",
                status="waiting",
            )
            return {
                "action": "wait",
                "wait_seconds": 86400,
                "rationale": "Repeated auto-reply detected (2x); backing off 24h instead of burning turns.",
            }
        store.create_or_update_conversation(
            conversation_id=conversation_id,
            merchant_id=effective_merchant_id,
            customer_id=effective_customer_id,
            trigger_id=trigger_id,
            send_as=conv.get("send_as") or "vera",
            status="ended",
        )
        return {
            "action": "end",
            "rationale": "Auto-reply repeated 3+ times with zero owner engagement; closing conversation cleanly.",
        }

    # 3. Busy / ask to wait
    if _matches_any(msg_lower, _WAIT_BUSY_PATTERNS):
        store.create_or_update_conversation(
            conversation_id=conversation_id,
            merchant_id=effective_merchant_id,
            customer_id=effective_customer_id,
            trigger_id=trigger_id,
            send_as=conv.get("send_as") or "vera",
            status="waiting",
        )
        return {
            "action": "wait",
            "wait_seconds": 1800,
            "rationale": "Merchant requested to follow up later; backing off 30 minutes.",
        }

    # 4. Out-of-scope / curveball (stay on mission politely, zero hallucination)
    if _matches_any(msg_lower, _OUT_OF_SCOPE_PATTERNS):
        topic_anchor = (
            top_digest.get("title")
            or (trigger.get("kind") or "").replace("_", " ")
            or active_offer
            or f"{biz_name}'s Google profile update"
        )
        body = (
            f"I can't assist with external tax/admin filings — I stay focused on {biz_name}'s growth on magicpin and Google. "
            f"Coming back to {topic_anchor}: ready for me to prepare the next draft? Reply YES."
        )
        body = strip_urls(sanitize_taboos(body, category))
        body = _ensure_non_repetitive(body, prev_bot_bodies, "on-mission redirect")
        store.create_or_update_conversation(
            conversation_id=conversation_id,
            merchant_id=effective_merchant_id,
            customer_id=effective_customer_id,
            trigger_id=trigger_id,
            send_as=conv.get("send_as") or "vera",
            turn={"from": "vera", "body": body, "ts": received_at},
        )
        return {
            "action": "send",
            "body": body,
            "cta": "binary_yes_no",
            "rationale": "Politely declined out-of-scope request and redirected back to the grounded merchant growth topic.",
        }

    # 5. Intent transition / commitment -> switch immediately to ACTION mode (zero qualifying questions)
    if _is_exact_affirmative(msg_lower) or _matches_any(msg_lower, _INTENT_COMMIT_PATTERNS):
        if "abstract" in msg_lower or trigger.get("kind") == "research_digest":
            summary_line = top_digest.get("summary") or "2-min clinical brief ready"
            content_lib = (category.get("patient_content_library") or [{}])[0]
            draft_snippet = content_lib.get("title") or "3-month vs 6-month care update"
            body = (
                f"Sending the brief now ({top_digest.get('source', 'category digest')}): {summary_line} "
                f"Here is your ready patient WhatsApp draft topic: \"{draft_snippet}\" for {biz_name}. "
                f"Reply CONFIRM to queue this as tomorrow's Google post."
            )
        else:
            offer_line = active_offer or f"{biz_name} local spotlight"
            loc_txt = f" in {locality}" if locality else ""
            body = (
                f"Done — moving straight to execution for {biz_name}{loc_txt}. "
                f"Drafting your Google Business post + customer WhatsApp card featuring {offer_line} right now. "
                f"Reply CONFIRM to publish and proceed with the next step."
            )
        body = strip_urls(sanitize_taboos(body, category))
        body = _ensure_non_repetitive(body, prev_bot_bodies, "ready to publish")
        store.create_or_update_conversation(
            conversation_id=conversation_id,
            merchant_id=effective_merchant_id,
            customer_id=effective_customer_id,
            trigger_id=trigger_id,
            send_as=conv.get("send_as") or "vera",
            turn={"from": "vera", "body": body, "ts": received_at},
        )
        return {
            "action": "send",
            "body": body,
            "cta": "binary_confirm_cancel",
            "rationale": "Merchant showed explicit commitment; switched immediately from pitching to concrete action execution.",
        }

    # 6. Objection handling (price/discount/doubt) -> concise value reframe without arguing
    if _matches_any(msg_lower, _OBJECTION_PATTERNS):
        perf = merchant.get("performance") or {}
        views = perf.get("views")
        metric_txt = f"Your listing already gets {views} monthly views — " if views else ""
        body = (
            f"Fair point, {salutation}. {metric_txt}We don't need heavy discounting; "
            f"highlighting {active_offer or 'a clear service entry point'} or sharing an educational post protects your positioning. "
            f"Reply YES if you want a no-discount draft to review."
        )
        body = strip_urls(sanitize_taboos(body, category))
        body = _ensure_non_repetitive(body, prev_bot_bodies, "no-discount option")
        store.create_or_update_conversation(
            conversation_id=conversation_id,
            merchant_id=effective_merchant_id,
            customer_id=effective_customer_id,
            trigger_id=trigger_id,
            send_as=conv.get("send_as") or "vera",
            turn={"from": "vera", "body": body, "ts": received_at},
        )
        return {
            "action": "send",
            "body": body,
            "cta": "binary_yes_no",
            "rationale": "Addressed merchant objection without arguing by reframing around non-discount visibility.",
        }

    # 7. General question / curious follow-up -> grounded answer + single clear next step
    perf = merchant.get("performance") or {}
    views = perf.get("views")
    calls = perf.get("calls")
    stats_txt = f" ({views} views, {calls} calls in 30d)" if views is not None else ""
    context_fact = (
        top_digest.get("actionable")
        or (f"Featuring {active_offer}" if active_offer else f"Updating {biz_name}'s Google post")
    )
    body = (
        f"Good question, {salutation} — for {biz_name}{stats_txt}, {context_fact}. "
        f"Here is the fastest next step: I can draft the ready text in 2 minutes for your approval. Reply CONFIRM to proceed."
    )
    body = strip_urls(sanitize_taboos(body, category))
    body = _ensure_non_repetitive(body, prev_bot_bodies, "next step ready")
    store.create_or_update_conversation(
        conversation_id=conversation_id,
        merchant_id=effective_merchant_id,
        customer_id=effective_customer_id,
        trigger_id=trigger_id,
        send_as=conv.get("send_as") or "vera",
        turn={"from": "vera", "body": body, "ts": received_at},
    )
    return {
        "action": "send",
        "body": body,
        "cta": "binary_confirm_cancel",
        "rationale": "Answered merchant query using verified account context and provided one low-friction next step.",
    }
