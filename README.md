# Vera Message Engine

This is a FastAPI service for magicpin's Vera challenge. It implements all five required `/v1/*` endpoints and a deterministic `compose(category, merchant, trigger, customer?)` function.

## Approach

Instead of sending raw JSON straight to an LLM and hoping it picks the right details, the engine splits the work into clear steps:

1. **State and dedup (`app/store.py`)**: Context updates are saved in SQLite keyed by `(scope, context_id, version)`. Duplicate or older versions return `409`, and payloads over 500 KB return `413`. It also tracks suppression keys, opt-outs, and repeated auto-replies.
2. **Trigger ranking (`app/engine/ranker.py`)**: On `/v1/tick`, expired triggers, suppressed keys, opted-out merchants, and unconsented customers are filtered out first. Remaining triggers are ranked by urgency and signal quality, capped at 20 actions per tick and at most one message per target.
3. **Message composition (`app/engine/composer.py`)**: Picks the main hook from the trigger, merchant metrics, offers, and category benchmarks, then writes a short message matching the category tone and the user's language preference (`en` or `hi-en` mix) with one clear CTA. A check in `app/engine/verifier.py` strips URLs and blocks category taboo words.
4. **Reply handling (`app/engine/reply_handler.py`)**: Tracks conversation history to spot canned auto-replies (flags once, waits 24h on the second, ends on the third), exits immediately on opt-out or hostility, redirects out-of-scope questions, and switches straight to action mode when the merchant says yes.

## Model Choice

The engine runs as a **deterministic rule-based planner and grounded template composer** by default (no external LLM call required at runtime). There is also an optional `VERA_USE_LLM=1` flag (`temperature=0`) that can polish drafts if an API key is configured, falling back to the deterministic draft if validation fails or times out.

## Tradeoffs

- **Speed and determinism vs. free-form phrasing**: Running deterministically keeps response times under a few milliseconds, avoids 30s timeouts or API rate limits, and guarantees numbers and citations are never made up. The downside is that phrasing across similar triggers is more structured than free-form LLM writing.
- **SQLite vs. in-memory only**: Using local SQLite adds a small disk write per request, which is worth it so state survives a process restart during the test window.
- **Helpful extra context**: Real-time appointment slot availability per merchant and past offer conversion rates by locality would make customer-facing messages more accurate.
