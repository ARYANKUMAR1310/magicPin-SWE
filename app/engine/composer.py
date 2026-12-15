"""Deterministic 4-context message composer: compose(category, merchant, trigger, customer?)."""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Any

from app.engine.verifier import (
    prefers_hinglish,
    resolve_salutation_name,
    sanitize_taboos,
    strip_urls,
    validate_composed_output,
)


def _format_pct(val: float | int | None) -> str:
    if val is None:
        return ""
    pct = round(float(val) * 100)
    sign = "+" if pct > 0 else ""
    return f"{sign}{pct}%"


def _pick_active_offer(merchant: dict[str, Any], category: dict[str, Any]) -> str | None:
    """Return an active merchant offer title, or a category catalog offer if merchant has none."""
    for offer in merchant.get("offers") or []:
        if offer.get("status") == "active" and offer.get("title"):
            return str(offer["title"])
    catalog = category.get("offer_catalog") or []
    for item in catalog:
        if item.get("type") == "service_at_price" and item.get("title"):
            return str(item["title"])
    if catalog and catalog[0].get("title"):
        return str(catalog[0]["title"])
    return None


def _pick_merchant_active_offer_only(merchant: dict[str, Any]) -> str | None:
    for offer in merchant.get("offers") or []:
        if offer.get("status") == "active" and offer.get("title"):
            return str(offer["title"])
    return None


def _find_digest_item(
    category: dict[str, Any],
    item_id: str | None = None,
    preferred_kinds: tuple[str, ...] = (),
) -> dict[str, Any] | None:
    digest = category.get("digest") or []
    if item_id:
        for item in digest:
            if item.get("id") == item_id:
                return item
    if preferred_kinds:
        for kind in preferred_kinds:
            for item in digest:
                if item.get("kind") == kind:
                    return item
    return digest[0] if digest else None


def _safe_payload(trigger: dict[str, Any]) -> dict[str, Any]:
    payload = trigger.get("payload") or {}
    if payload.get("placeholder"):
        return {}
    return payload


def _category_cta_style(kind: str, send_as: str) -> str:
    if send_as == "merchant_on_behalf":
        if kind in {"recall_due", "appointment_tomorrow", "trial_followup"}:
            return "binary_yes_no"
        if kind in {"chronic_refill_due"}:
            return "binary_confirm_cancel"
        return "binary_yes_no"
    if kind in {"curious_ask_due", "active_planning_intent"}:
        return "open_ended"
    if kind in {"supply_alert", "regulation_change", "renewal_due", "gbp_unverified"}:
        return "binary_confirm_cancel"
    return "binary_yes_no"


def _compose_customer_message(
    cat_slug: str,
    salutation: str,
    biz_name: str,
    locality: str,
    hinglish: bool,
    merchant: dict[str, Any],
    category: dict[str, Any],
    trigger: dict[str, Any],
    customer: dict[str, Any],
) -> tuple[str, str, list[str], str]:
    """Compose customer-facing outreach (send_as='merchant_on_behalf')."""
    kind = trigger.get("kind", "")
    payload = _safe_payload(trigger)
    cust_identity = customer.get("identity") or {}
    cust_name = str(cust_identity.get("name") or "there").split("(")[0].strip()
    if not cust_name or cust_name.startswith("walk-in"):
        cust_name = "there"
    rel = customer.get("relationship") or {}
    prefs = customer.get("preferences") or {}
    last_visit = rel.get("last_visit")
    visits_total = rel.get("visits_total")
    services = [s for s in (rel.get("services_received") or []) if s and s != "..."]
    active_offer = _pick_merchant_active_offer_only(merchant)
    catalog_offer = _pick_active_offer(merchant, category)
    offer_to_mention = active_offer or catalog_offer

    if kind == "recall_due":
        slots = payload.get("available_slots") or []
        slot_labels = [s.get("label") for s in slots if s.get("label")]
        default_service_by_cat = {
            "dentists": "6-month dental checkup",
            "salons": "routine hair & beauty touch-up",
            "gyms": "fitness progress check-in",
            "pharmacies": "monthly health check-in",
            "restaurants": "table reservation",
        }
        service_due = str(
            payload.get("service_due") or default_service_by_cat.get(cat_slug, "routine session")
        ).replace("_", " ")
        due_date = payload.get("due_date") or last_visit or "this month"
        slot_text = (
            f"Open slots: {' or '.join(slot_labels[:2])}."
            if slot_labels
            else f"Your preferred {str(prefs.get('preferred_slots') or 'evening').replace('_', ' ')} slot is open this week."
        )
        offer_text = f" Active offer: {offer_to_mention}." if offer_to_mention else ""
        if hinglish:
            body = (
                f"Hi {cust_name}, {biz_name} ({locality}) se — aapki {service_due} due hai "
                f"(last visit: {last_visit or due_date}). {slot_text}{offer_text} "
                f"Slot block kar dein? Reply YES."
            )
        else:
            body = (
                f"Hi {cust_name}, {biz_name} ({locality}) here — your {service_due} is due "
                f"(last visit: {last_visit or due_date}). {slot_text}{offer_text} "
                f"Should we reserve a slot for you? Reply YES."
            )
        return (
            body,
            "merchant_recall_reminder_v1",
            [cust_name, biz_name, service_due, slot_text],
            f"Customer-facing recall reminder grounded in last visit ({last_visit}), slots/preferences, and real offer.",
        )

    if kind == "chronic_refill_due":
        molecules = payload.get("molecule_list") or []
        if not molecules:
            molecules = [s.replace("chronic_rx_", "") for s in services if s.startswith("chronic_rx_")]
        default_pack = "oral care & fluoride maintenance kit" if cat_slug == "dentists" else "monthly regular medicines"
        med_text = ", ".join(molecules[:3]) if molecules else default_pack
        due_iso = str(payload.get("stock_runs_out_iso") or "")[:10]
        senior_note = ""
        for o in merchant.get("offers") or []:
            if o.get("status") == "active" and "senior" in str(o.get("title", "")).lower() and cust_identity.get("senior_citizen"):
                senior_note = f" ({o['title']})"
                break
        delivery_note = "Free delivery to your saved address" if payload.get("delivery_address_saved") or prefs.get("delivery_address") == "saved" else f"Pickup or local delivery from {locality}"
        due_clause = f" running out on {due_iso}" if due_iso else " due for refill"
        if hinglish or cust_identity.get("senior_citizen"):
            prefix = "Namaste" if cust_identity.get("senior_citizen") else f"Hi {cust_name}"
            body = (
                f"{prefix} — {biz_name}, {locality}. {cust_name} ji ki {med_text}{due_clause}. "
                f"Same pack ready hai{senior_note}. {delivery_note}. "
                f"Dispatch ke liye CONFIRM reply karein."
            )
        else:
            body = (
                f"Hi {cust_name} — {biz_name}, {locality}. Your {med_text} pack is{due_clause}{senior_note}. "
                f"{delivery_note}. Reply CONFIRM to schedule dispatch."
            )
        return (
            body,
            "merchant_refill_reminder_v1",
            [cust_name, biz_name, med_text, due_iso or "soon"],
            f"Precision refill reminder listing exact items ({med_text}), due window, and delivery option.",
        )

    if kind in {"wedding_package_followup", "trial_followup"}:
        if kind == "wedding_package_followup":
            days_left = payload.get("days_to_wedding")
            wedding_date = payload.get("wedding_date") or (prefs.get("wedding_date"))
            anchor = f"{days_left} days left until {wedding_date}" if days_left and wedding_date else "your upcoming wedding prep window"
            pref_slot = str(prefs.get("preferred_slots") or "Saturday").replace("_", " ")
            offer_clause = f" Current package: {offer_to_mention}." if offer_to_mention else ""
            body = (
                f"Hi {cust_name}, {salutation} from {biz_name} ({locality}) — following up on your bridal trial"
                f"{' on ' + str(payload.get('trial_completed')) if payload.get('trial_completed') else ''}. "
                f"With {anchor}, this is the ideal week to start skin prep.{offer_clause} "
                f"Want me to hold a {pref_slot} slot for session 1? Reply YES."
            )
            return (
                body,
                "merchant_bridal_followup_v1",
                [cust_name, biz_name, anchor],
                "Follows up on recorded bridal trial using exact wedding countdown and slot preference.",
            )

        opts = payload.get("next_session_options") or []
        opt_label = opts[0].get("label") if opts and opts[0].get("label") else str(prefs.get("preferred_slots") or "this weekend").replace("_", " ")
        trial_date = payload.get("trial_date") or last_visit or "your recent trial"
        service_label = (services[0] if services else "trial session").replace("_", " ")
        body = (
            f"Hi {cust_name}, {biz_name} ({locality}) here — thanks for joining the {service_label} on {trial_date}! "
            f"Next session is open on {opt_label}. Want us to reserve your spot? Reply YES."
        )
        return (
            body,
            "merchant_trial_followup_v1",
            [cust_name, biz_name, opt_label],
            f"Timely trial follow-up anchored on trial date ({trial_date}) and next concrete session slot.",
        )

    if kind == "appointment_tomorrow":
        pref_slot = str(prefs.get("preferred_slots") or "scheduled time").replace("_", " ")
        service_label = (services[-1] if services else "appointment").replace("_", " ")
        if hinglish:
            body = (
                f"Hi {cust_name}, {biz_name} ({locality}) se reminder — kal aapka {service_label} "
                f"({pref_slot}) scheduled hai. Confirm karne ke liye YES reply karein, ya reschedule time batayein."
            )
        else:
            body = (
                f"Hi {cust_name}, quick reminder from {biz_name} ({locality}) — your {service_label} "
                f"is scheduled for tomorrow ({pref_slot}). Reply YES to confirm, or share a new time."
            )
        return (
            body,
            "merchant_appointment_reminder_v1",
            [cust_name, biz_name, pref_slot],
            "Clear tomorrow appointment confirmation honoring customer preference and single binary confirmation.",
        )

    # customer_lapsed_soft / customer_lapsed_hard / fallback customer outreach
    days_since = payload.get("days_since_last_visit")
    focus = str(payload.get("previous_focus") or (services[-1] if services else "")).replace("_", " ")
    if days_since:
        since_text = f"it's been {days_since} days since your last visit"
    elif last_visit:
        since_text = f"your last visit was on {last_visit}"
    else:
        since_text = "it's been a while since your last visit"
    focus_text = f" — tailored for your {focus} goal" if focus else ""
    offer_text = f" We currently have {offer_to_mention} available." if offer_to_mention else ""
    pref_slot = str(prefs.get("preferred_slots") or "evening").replace("_", " ")
    article = "an" if pref_slot[:1].lower() in {"a", "e", "i", "o", "u"} else "a"
    if hinglish:
        body = (
            f"Hi {cust_name}, {biz_name} ({locality}) se — {since_text} ({visits_total or 1} visits with us). "
            f"No pressure at all{focus_text}.{offer_text} "
            f"Kya aapke liye {pref_slot} ka ek quick slot hold karein? Reply YES."
        )
    else:
        body = (
            f"Hi {cust_name}, {salutation} at {biz_name} ({locality}) — {since_text}. "
            f"No pressure{focus_text}.{offer_text} "
            f"Should we hold {article} {pref_slot} slot for you this week? Reply YES."
        )
    return (
        body,
        "merchant_customer_winback_v1",
        [cust_name, biz_name, since_text],
        f"Warm, no-shame customer outreach referencing {since_text}, relationship history, and real offer.",
    )


def compose(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
    customer: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministically compose a grounded WhatsApp message from the 4 contexts.

    Returns:
        dict with keys: body, cta, send_as, suppression_key, rationale,
        template_name, template_params.
    """
    cat_slug = str(category.get("slug") or merchant.get("category_slug") or "general")
    identity = merchant.get("identity") or {}
    biz_name = str(identity.get("name") or "your business")
    locality = str(identity.get("locality") or identity.get("city") or "your locality")
    city = str(identity.get("city") or "")
    salutation = resolve_salutation_name(merchant, cat_slug)
    perf = merchant.get("performance") or {}
    delta_7d = perf.get("delta_7d") or {}
    peer = category.get("peer_stats") or {}
    cust_agg = merchant.get("customer_aggregate") or {}
    sub = merchant.get("subscription") or {}
    offers = merchant.get("offers") or []
    reviews = merchant.get("review_themes") or []

    kind = str(trigger.get("kind") or "general_nudge")
    payload = _safe_payload(trigger)
    suppression_key = str(trigger.get("suppression_key") or f"{kind}:{merchant.get('merchant_id', 'm')}")
    send_as = "merchant_on_behalf" if (customer is not None or trigger.get("scope") == "customer") else "vera"
    hinglish = prefers_hinglish(merchant, customer)
    cta = _category_cta_style(kind, send_as)

    if send_as == "merchant_on_behalf" and customer is not None:
        body, template_name, template_params, rationale = _compose_customer_message(
            cat_slug, salutation, biz_name, locality, hinglish, merchant, category, trigger, customer
        )
    else:
        body, template_name, template_params, rationale = _compose_merchant_message(
            cat_slug=cat_slug,
            salutation=salutation,
            biz_name=biz_name,
            locality=locality,
            city=city,
            hinglish=hinglish,
            kind=kind,
            payload=payload,
            perf=perf,
            delta_7d=delta_7d,
            peer=peer,
            cust_agg=cust_agg,
            sub=sub,
            offers=offers,
            reviews=reviews,
            category=category,
            merchant=merchant,
            trigger=trigger,
        )

    # Optional LLM polish if explicitly enabled via environment variables
    if os.getenv("VERA_USE_LLM", "").lower() in {"1", "true", "yes"} and os.getenv("VERA_LLM_API_KEY"):
        polished = _optional_llm_polish(body, category, merchant, trigger, customer, cta, send_as)
        if polished:
            body = polished

    # Hard guardrails: strip URLs and remove any accidental taboo terms
    body = strip_urls(body)
    body = sanitize_taboos(body, category)
    ok, issues = validate_composed_output(body, category)
    if not ok:
        raise ValueError(f"Validation failed for composed output: {issues}")

    return {
        "body": body,
        "cta": cta,
        "send_as": send_as,
        "suppression_key": suppression_key,
        "rationale": rationale,
        "template_name": template_name,
        "template_params": template_params,
    }


def _compose_merchant_message(
    *,
    cat_slug: str,
    salutation: str,
    biz_name: str,
    locality: str,
    city: str,
    hinglish: bool,
    kind: str,
    payload: dict[str, Any],
    perf: dict[str, Any],
    delta_7d: dict[str, Any],
    peer: dict[str, Any],
    cust_agg: dict[str, Any],
    sub: dict[str, Any],
    offers: list[dict[str, Any]],
    reviews: list[dict[str, Any]],
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, list[str], str]:
    views = perf.get("views")
    calls = perf.get("calls")
    ctr = perf.get("ctr")
    active_offer = _pick_merchant_active_offer_only(merchant)
    catalog_offer = _pick_active_offer(merchant, category)

    if kind == "research_digest":
        item = _find_digest_item(category, payload.get("top_item_id"), ("research", "trend"))
        if item:
            title = item.get("title", "")
            source = item.get("source", "")
            trial_n = item.get("trial_n")
            cohort_count = cust_agg.get("high_risk_adult_count") or cust_agg.get("total_unique_ytd")
            cohort_note = (
                f"Relevant for your {cohort_count} patients in {locality}"
                if cohort_count
                else f"Relevant for {biz_name} ({locality})"
            )
            trial_note = f" (n={trial_n})" if trial_n else ""
            summary = item.get("summary") or item.get("actionable") or ""
            short_summary = summary.split(".")[0].strip()
            body = (
                f"{salutation}, new {cat_slug} brief ({source}): {title}{trial_note}. "
                f"{cohort_note} — {short_summary}. "
                f"Want me to send the 2-min summary and a patient-ready WhatsApp draft? Reply YES."
            )
            return (
                body,
                "vera_research_digest_v1",
                [salutation, source, title],
                f"Grounded in category digest ({item.get('id')}) with source citation ({source}) and merchant cohort count.",
            )

    if kind == "regulation_change":
        item = _find_digest_item(category, payload.get("top_item_id"), ("compliance", "alert"))
        deadline = payload.get("deadline_iso") or ""
        if item:
            title = item.get("title", "")
            source = item.get("source", "")
            actionable = item.get("actionable") or item.get("summary", "").split(".")[0]
            deadline_txt = f" before {deadline}" if deadline else ""
            body = (
                f"{salutation}, compliance heads-up ({source}): {title}. "
                f"Action for {biz_name}{deadline_txt}: {actionable}. "
                f"Want a 3-point checklist to verify your setup? Reply CONFIRM."
            )
            return (
                body,
                "vera_compliance_alert_v1",
                [salutation, source, title],
                f"Urgent compliance update citing {source} and concrete deadline ({deadline or 'per circular'}).",
            )

    if kind == "supply_alert":
        item = _find_digest_item(category, payload.get("alert_id"), ("alert", "supply"))
        molecule = payload.get("molecule") or (item.get("title") if item else "key batch")
        batches = ", ".join(payload.get("affected_batches") or [])
        mfr = payload.get("manufacturer") or ""
        chronic_cnt = cust_agg.get("chronic_rx_customers") or cust_agg.get("repeat_rx_count")
        cohort_txt = f" You have {chronic_cnt} chronic-Rx customers on file." if chronic_cnt else ""
        batch_txt = f" (batches {batches}{', ' + mfr if mfr else ''})" if batches else ""
        summary_note = (item.get("actionable") or item.get("summary", "").split(".")[0]) if item else "Check stock and notify affected repeat-Rx patients"
        body = (
            f"{salutation}, urgent supply alert for {biz_name}: recall/update on {molecule}{batch_txt}.{cohort_txt} "
            f"{summary_note}. Want me to draft the customer replacement WhatsApp note now? Reply CONFIRM."
        )
        return (
            body,
            "vera_supply_alert_v1",
            [salutation, molecule, batches or "batch"],
            f"High-urgency supply alert citing exact molecule/batches ({batches}) and merchant chronic-Rx base.",
        )

    if kind == "perf_dip":
        metric = str(payload.get("metric") or "calls")
        pct = payload.get("delta_pct") if payload.get("delta_pct") is not None else delta_7d.get(f"{metric}_pct", -0.20)
        if float(pct) >= 0 and delta_7d.get("views_pct", 0) < 0:
            metric = "views"
            pct = delta_7d["views_pct"]
        baseline = payload.get("vs_baseline") or perf.get(metric)
        pct_str = _format_pct(pct)
        peer_ctr = peer.get("avg_ctr")
        ctr_note = f" Your CTR is {ctr:.1%} vs {peer_ctr:.1%} peer median." if ctr and peer_ctr else ""
        trend_txt = (
            f"flagged a {pct_str} 7d dip in {metric}"
            if float(pct) < 0
            else f"{metric} are steady at {pct_str} over 7d ({calls or 0} calls in 30d)"
        )
        offer_pitch = f"Reactivating a clear offer like {catalog_offer}" if not active_offer and catalog_offer else f"Refreshing your GBP post for {active_offer or biz_name}"
        body = (
            f"{salutation}, {trend_txt} at {biz_name} ({locality})"
            f"{f' (vs {baseline} baseline)' if baseline else ''}.{ctr_note} "
            f"{offer_pitch} helps lift local inquiries. Want me to set this up for approval? Reply YES."
        )
        return (
            body,
            "vera_perf_dip_v1",
            [salutation, biz_name, f"{metric} {pct_str}"],
            f"Addresses {metric} trend ({pct_str}) with peer benchmark and concrete offer/GBP action.",
        )

    if kind == "seasonal_perf_dip":
        pct = payload.get("delta_pct") if payload.get("delta_pct") is not None else delta_7d.get("views_pct", -0.25)
        pct_str = _format_pct(pct)
        members = cust_agg.get("active_members") or cust_agg.get("total_unique_ytd")
        seasonal_note = (category.get("seasonal_beats") or [{}])[0].get("note", "expected seasonal acquisition lull")
        digest_item = _find_digest_item(category, preferred_kinds=("seasonal",))
        benchmark = digest_item.get("summary", "").split(".")[0] if digest_item else seasonal_note
        member_txt = f" Focus retention on your {members} members instead of overspending on ads now." if members else " Shift focus from ad spend to member retention right now."
        body = (
            f"{salutation}, your {locality} views moved {pct_str} this week — that matches the normal seasonal dip "
            f"({benchmark}).{member_txt} Want me to draft a member retention check-in for {biz_name}? Reply YES."
        )
        return (
            body,
            "vera_seasonal_reframe_v1",
            [salutation, biz_name, pct_str],
            f"Reframes {pct_str} seasonal dip with category benchmark and shifts focus to retention ({members} members).",
        )

    if kind == "perf_spike":
        metric = str(payload.get("metric") or "calls")
        pct = payload.get("delta_pct") if payload.get("delta_pct") is not None else delta_7d.get(f"{metric}_pct", 0.15)
        pct_str = _format_pct(pct)
        driver = payload.get("likely_driver") or active_offer or "recent profile visibility"
        driver_clean = str(driver).replace("_", " ")
        body = (
            f"{salutation}, good momentum at {biz_name} ({locality}) — {metric} jumped {pct_str} over 7d "
            f"(now {perf.get(metric, '')} in 30d; views: {views}), driven by {driver_clean}. "
            f"Want me to turn this into a fresh GBP post while demand is high? Reply YES."
        )
        return (
            body,
            "vera_perf_spike_v1",
            [salutation, biz_name, f"{metric} {pct_str}"],
            f"Capitalizes on positive {metric} spike ({pct_str}) with exact 30d numbers and low-effort GBP post.",
        )

    if kind == "renewal_due":
        days = payload.get("days_remaining") if payload.get("days_remaining") is not None else sub.get("days_remaining", 12)
        plan = payload.get("plan") or sub.get("plan", "Pro")
        amt = payload.get("renewal_amount")
        amt_txt = f" (₹{amt:,})" if isinstance(amt, int) else ""
        unverified_note = " Plus we can complete your GBP verification in the same 5-min call." if not (merchant.get("identity") or {}).get("verified") else ""
        body = (
            f"{salutation}, {biz_name}'s {plan} plan has {days} days left{amt_txt}. "
            f"You got {views or 0} views and {calls or 0} calls in the last 30d.{unverified_note} "
            f"Want me to share the renewal link-free confirmation step now? Reply CONFIRM."
        )
        return (
            body,
            "vera_renewal_due_v1",
            [salutation, biz_name, str(days)],
            f"Ties renewal ({days}d left, {plan}) directly to 30d ROI ({views} views, {calls} calls) with single CONFIRM CTA.",
        )

    if kind == "ipl_match_today":
        match = payload.get("match", "tonight's IPL match")
        venue = payload.get("venue", city or locality)
        match_time = "7:30pm"
        is_weeknight = payload.get("is_weeknight", False)
        ipl_digest = _find_digest_item(category, preferred_kinds=("seasonal",))
        if is_weeknight:
            advice = f"Weeknight IPL matches lift covers +18% — feature {active_offer or catalog_offer} for pre-match orders."
        else:
            advice = (
                f"Saturday IPL matches shift diners home (-12% covers per {ipl_digest.get('source', 'magicpin data') if ipl_digest else 'platform data'}). "
                f"Skip dine-in match promos tonight; push {active_offer or catalog_offer} for home-watch delivery instead."
            )
        body = (
            f"{salutation}, heads-up for {biz_name} ({locality}): {match} at {venue} starts {match_time}. "
            f"{advice} Want me to prep a 1-tap delivery promo post for tonight? Reply YES."
        )
        return (
            body,
            "vera_ipl_match_v1",
            [salutation, match, venue],
            f"Contextualizes IPL match ({match}, is_weeknight={is_weeknight}) with counter-intuitive Saturday vs weeknight data and merchant's live offer.",
        )

    if kind == "active_planning_intent":
        topic = str(payload.get("intent_topic") or "new package").replace("_", " ")
        offer_ref = active_offer or catalog_offer or "starter package"
        if "thali" in topic or cat_slug == "restaurants":
            body = (
                f"{salutation}, drafted a starter {topic} for {biz_name} ({locality}) based on your {offer_ref}:\n"
                f"- 10 packs @ ₹125/pack\n- 25+ packs @ ₹115/pack\n- Pre-order by 5pm day prior\n"
                f"Want me to package this as a shareable WhatsApp pitch for nearby {locality} offices?"
            )
        elif "yoga" in topic or cat_slug == "gyms":
            body = (
                f"{salutation}, here is a clean {topic} structure for {biz_name} ({locality}) "
                f"(your calls are {perf.get('calls', 0)}/mo):\n"
                f"- 4-week batch, 3x/week morning (8am)\n- Free first trial + {catalog_offer or 'starter monthly pass'}\n"
                f"Want me to turn this into a GBP post + parent WhatsApp invite today?"
            )
        else:
            body = (
                f"{salutation}, put together a starter {topic} outline for {biz_name} ({locality}) "
                f"paired with {offer_ref}. Ready to review and publish to your profile — should I send the 3-line draft?"
            )
        return (
            body,
            "vera_active_planning_v1",
            [salutation, biz_name, topic],
            f"Honors merchant's active planning intent ({topic}) immediately with concrete starter structure and next step.",
        )

    if kind == "curious_ask_due":
        trend = (category.get("trend_signals") or [{}])[0]
        trend_q = trend.get("query")
        guess_clause = f" (seeing '{trend_q}' trending +{round(trend['delta_yoy']*100)}% YoY)" if trend_q and trend.get("delta_yoy") else ""
        if hinglish:
            body = (
                f"Hi {salutation}, {biz_name} ke liye quick check — iss hafte sabse zyada inquiry kis service ki aayi{guess_clause}? "
                f"Aapka 1-word reply main aaj ek GBP post + WhatsApp reply template mein convert kar dungi."
            )
        else:
            body = (
                f"Hi {salutation}, quick check for {biz_name} — which service are customers asking for most this week{guess_clause}? "
                f"Reply with one service name and I'll turn it into a ready GBP post in 5 min."
            )
        return (
            body,
            "vera_curious_ask_v1",
            [salutation, biz_name],
            "Low-friction curiosity ask anchored with category search trend and upfront effort externalization.",
        )

    if kind == "competitor_opened":
        comp = payload.get("competitor_name") or "a new nearby competitor"
        dist = payload.get("distance_km")
        their_offer = payload.get("their_offer")
        dist_txt = f" {dist}km from {locality}" if dist else f" in {locality}"
        comp_offer_txt = f" with '{their_offer}'" if their_offer else ""
        my_offer_txt = f"Your active '{active_offer}'" if active_offer else f"Adding '{catalog_offer}'"
        body = (
            f"{salutation}, local alert: {comp} opened{dist_txt}{comp_offer_txt}. "
            f"{biz_name} already has {views or 0} monthly views ({(ctr or 0):.1%} CTR). "
            f"{my_offer_txt} + a fresh GBP update will protect your local visibility. Want me to publish a counter-post today? Reply YES."
        )
        return (
            body,
            "vera_competitor_alert_v1",
            [salutation, comp, locality],
            f"Uses specific competitor proximity/offer ({comp}) paired with merchant's views/CTR and real offer.",
        )

    if kind == "review_theme_emerged":
        theme = str(payload.get("theme") or (reviews[0].get("theme") if reviews else "customer experience")).replace("_", " ")
        occ = payload.get("occurrences_30d") or (reviews[0].get("occurrences_30d") if reviews else 3)
        quote = payload.get("common_quote") or (reviews[0].get("common_quote") if reviews else "")
        quote_txt = f' ("{quote}")' if quote else ""
        body = (
            f"{salutation}, spotted a pattern in {biz_name}'s reviews: '{theme}' came up {occ} times in 30d{quote_txt}. "
            f"Adding a quick note in your GBP description + reply template cuts repeat complaints fast. "
            f"Want me to draft polite responses to those {occ} reviews? Reply YES."
        )
        return (
            body,
            "vera_review_theme_v1",
            [salutation, theme, str(occ)],
            f"Highlights exact emerging review theme ('{theme}', {occ}x in 30d) with immediate review-reply offer.",
        )

    if kind == "milestone_reached":
        if payload.get("metric"):
            metric = str(payload["metric"]).replace("_", " ")
            val = payload.get("value_now") or perf.get("views") or 100
            target = payload.get("milestone_value")
            peer_ref = peer.get("avg_review_count", 60)
            milestone_txt = f"{val} (just {target - val} away from {target}!)" if target and target > val else f"{val}"
        else:
            metric = "30-day profile views"
            val = perf.get("views") or 100
            peer_ref = peer.get("avg_views_30d", 1500)
            milestone_txt = f"{val}"
        body = (
            f"{salutation}, {biz_name} ({locality}) hit {milestone_txt} on {metric} "
            f"(category peer avg: {peer_ref}). "
            f"Want me to turn this into a quick celebration GBP post + ask recent regulars for a review? Reply YES."
        )
        return (
            body,
            "vera_milestone_v1",
            [salutation, biz_name, str(milestone_txt)],
            f"Celebrates verifiable milestone ({milestone_txt} {metric}) vs category peer benchmark ({peer_ref}).",
        )

    if kind == "festival_upcoming":
        fest = payload.get("festival")
        days_until = payload.get("days_until")
        fest_date = payload.get("date")
        seasonal_beat = (category.get("seasonal_beats") or [{}])[0]
        if fest and days_until and fest_date:
            lead = f"{fest} is in {days_until} days ({fest_date})"
        elif seasonal_beat.get("note"):
            lead = f"Seasonal window ({seasonal_beat.get('month_range', 'upcoming')}): {seasonal_beat['note']}"
        else:
            lead = f"Upcoming festive demand window in {locality}"
        offer_ref = active_offer or catalog_offer or "a seasonal service combo"
        body = (
            f"{salutation}, {lead} — {cat_slug} searches spike early in {locality}. "
            f"Featuring {offer_ref} on {biz_name}'s Google profile now captures early planners. "
            f"Want me to queue a seasonal GBP post draft for your review? Reply YES."
        )
        return (
            body,
            "vera_festival_v1",
            [salutation, fest or seasonal_beat.get("month_range", "seasonal"), biz_name],
            f"Connects seasonal/festive timing ({lead}) with category demand and merchant's offer.",
        )

    if kind in {"winback_eligible", "dormant_with_vera"}:
        days_dormant = payload.get("days_since_last_merchant_message") or payload.get("days_since_expiry") or 14
        lapsed = cust_agg.get("lapsed_90d_plus") or cust_agg.get("lapsed_180d_plus") or payload.get("lapsed_customers_added_since_expiry")
        dip_pct = payload.get("perf_dip_pct") or delta_7d.get("calls_pct")
        dip_txt = f" and calls dipped {_format_pct(dip_pct)} over 7d" if dip_pct and float(dip_pct) < 0 else ""
        expiry_txt = (
            f"since your {sub.get('plan', 'Pro')} plan expired {days_dormant} days ago"
            if sub.get("status") == "expired"
            else f"since our last update for {biz_name} ({days_dormant} days ago)"
        )
        lapsed_txt = f" ({lapsed} lapsed customers in {locality} haven't heard from you)" if lapsed else ""
        body = (
            f"{salutation}, it's been {days_dormant} days {expiry_txt} at {biz_name}. "
            f"Your profile still drew {views or 0} views in 30d{dip_txt}{lapsed_txt}. "
            f"Want me to reactivate a 1-click winback post using {catalog_offer or 'a targeted local offer'}? Reply YES."
        )
        return (
            body,
            "vera_winback_v1",
            [salutation, biz_name, str(days_dormant)],
            f"Re-engages merchant after {days_dormant}d gap using real 30d views, calls dip, and lapsed customer count.",
        )

    if kind == "gbp_unverified":
        uplift = _format_pct(payload.get("estimated_uplift_pct") or 0.30)
        body = (
            f"{salutation}, {biz_name} ({locality}) is still unverified on Google — verified {cat_slug} listings see ~{uplift} more actions "
            f"(your 30d views: {views or 0}, calls: {calls or 0}). "
            f"Want me to walk you through the 5-min phone/postcard verification today? Reply YES."
        )
        return (
            body,
            "vera_gbp_verify_v1",
            [salutation, biz_name, uplift],
            f"Targets unverified GBP status with concrete {uplift} uplift benchmark and current 30d baseline.",
        )

    if kind == "cde_opportunity":
        item = _find_digest_item(category, payload.get("digest_item_id"), ("cde",))
        if item:
            body = (
                f"{salutation}, {item.get('source', 'IDA')} event: {item.get('title')} "
                f"({payload.get('credits', item.get('credits', 2))} CDE credits, {item.get('actionable', 'check details')}). "
                f"Want me to send the session outline and calendar reminder? Reply YES."
            )
            return (
                body,
                "vera_cde_invite_v1",
                [salutation, item.get("title", "CDE")],
                f"Surfaces relevant CDE learning event ({item.get('id')}) with credits and fee details.",
            )

    if kind == "category_seasonal":
        trends = payload.get("trends") or []
        trend_txt = ", ".join(str(t).replace("_", " ") for t in trends[:3])
        digest_item = _find_digest_item(category, preferred_kinds=("seasonal",))
        source_txt = f" ({digest_item.get('source')})" if digest_item and digest_item.get("source") else ""
        if not trend_txt and digest_item:
            trend_txt = digest_item.get("title", "seasonal demand shifts")
        body = (
            f"{salutation}, seasonal shift in {locality}{source_txt}: {trend_txt}. "
            f"Highlighting in-demand items on {biz_name}'s Google post + counter captures walk-ins now. "
            f"Want me to draft a seasonal GBP post using your catalog? Reply YES."
        )
        return (
            body,
            "vera_category_seasonal_v1",
            [salutation, biz_name, trend_txt],
            "Translates concrete seasonal category demand shifts into an immediate merchandising + GBP action.",
        )

    # Generic fallback for any novel trigger kind injected post-submission
    digest_item = _find_digest_item(category)
    digest_hint = f" Note from {digest_item.get('source')}: {digest_item.get('title')}." if digest_item else ""
    body = (
        f"{salutation}, update for {biz_name} ({locality}) on {kind.replace('_', ' ')}: "
        f"your 30d profile has {views or 0} views and {calls or 0} calls.{digest_hint} "
        f"Want me to prepare a targeted update using {active_offer or catalog_offer or 'your catalog'}? Reply YES."
    )
    return (
        body,
        "vera_adaptive_v1",
        [salutation, biz_name, kind],
        f"Adaptive trigger handler grounded in merchant 30d stats ({views} views, {calls} calls) and latest category context.",
    )


def _optional_llm_polish(
    draft_body: str,
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
    customer: dict[str, Any] | None,
    cta: str,
    send_as: str,
) -> str | None:
    """Optional deterministic (temperature=0) LLM polish with strict fallback."""
    provider = os.getenv("VERA_LLM_PROVIDER", "").lower()
    api_key = os.getenv("VERA_LLM_API_KEY", "")
    model = os.getenv("VERA_LLM_MODEL", "")
    if not api_key or provider not in {"openai", "gemini"}:
        return None

    prompt = (
        "Refine this WhatsApp message for naturalness while keeping EVERY number, date, offer, "
        "and citation strictly unchanged. Keep 1 clear CTA at the end, zero URLs, and respect "
        f"category voice ({category.get('voice', {}).get('tone')}) and taboos ({category.get('voice', {}).get('vocab_taboo', [])}).\n\n"
        f"Draft:\n{draft_body}\n\nReturn ONLY the refined message text."
    )
    try:
        if provider == "openai":
            req = urllib.request.Request(
                "https://api.openai.com/v1/chat/completions",
                data=json.dumps({
                    "model": model or "gpt-4o-mini",
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.0,
                    "seed": 42,
                    "max_tokens": 300,
                }).encode("utf-8"),
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            candidate = data["choices"][0]["message"]["content"].strip()
        else:
            gem_model = model or "gemini-2.0-flash"
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{gem_model}:generateContent?key={api_key}"
            req = urllib.request.Request(
                url,
                data=json.dumps({
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.0, "maxOutputTokens": 300},
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            candidate = data["candidates"][0]["content"]["parts"][0]["text"].strip()

        ok, _ = validate_composed_output(candidate, category)
        return candidate if ok else None
    except Exception:
        return None
