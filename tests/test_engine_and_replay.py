"""Integration tests for 30 canonical test pairs, determinism, consent gating, adaptive injection, and replay scenarios."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.engine.verifier import contains_url, find_taboo_violations
from app.main import app
from bot import compose


EXPANDED_DIR = Path(__file__).resolve().parent.parent / "expanded"


def _load_expanded():
    categories = {}
    for f in (EXPANDED_DIR / "categories").glob("*.json"):
        data = json.loads(f.read_text(encoding="utf-8"))
        categories[data["slug"]] = data

    merchants = {}
    for f in (EXPANDED_DIR / "merchants").glob("*.json"):
        data = json.loads(f.read_text(encoding="utf-8"))
        merchants[data["merchant_id"]] = data

    customers = {}
    for f in (EXPANDED_DIR / "customers").glob("*.json"):
        data = json.loads(f.read_text(encoding="utf-8"))
        customers[data["customer_id"]] = data

    triggers = {}
    for f in (EXPANDED_DIR / "triggers").glob("*.json"):
        data = json.loads(f.read_text(encoding="utf-8"))
        triggers[data["id"]] = data

    test_pairs = json.loads((EXPANDED_DIR / "test_pairs.json").read_text(encoding="utf-8"))["pairs"]
    return categories, merchants, customers, triggers, test_pairs


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "test_full.db"))
    with TestClient(app) as c:
        yield c


def test_compose_30_canonical_pairs_and_determinism() -> None:
    categories, merchants, customers, triggers, test_pairs = _load_expanded()
    assert len(test_pairs) == 30

    first_run = []
    second_run = []
    for pair in test_pairs:
        trigger = triggers[pair["trigger_id"]]
        merchant = merchants[pair["merchant_id"]]
        category = categories[merchant["category_slug"]]
        customer = customers[pair["customer_id"]] if pair["customer_id"] else None

        res1 = compose(category, merchant, trigger, customer)
        res2 = compose(category, merchant, trigger, customer)
        first_run.append(res1)
        second_run.append(res2)

        for key in ("body", "cta", "send_as", "suppression_key", "rationale", "template_name", "template_params"):
            assert key in res1
        assert res1["body"].strip()
        assert not contains_url(res1["body"])
        assert find_taboo_violations(res1["body"], category) == []
        assert res1["send_as"] == ("merchant_on_behalf" if customer is not None else "vera")

    assert first_run == second_run


def test_full_warmup_tick_caps_and_consent_gate(client: TestClient) -> None:
    categories, merchants, customers, triggers, _ = _load_expanded()

    for slug, cat in categories.items():
        assert client.post("/v1/context", json={"scope": "category", "context_id": slug, "version": 1, "payload": cat}).status_code == 200
    for mid, m in merchants.items():
        assert client.post("/v1/context", json={"scope": "merchant", "context_id": mid, "version": 1, "payload": m}).status_code == 200
    for cid, c in customers.items():
        assert client.post("/v1/context", json={"scope": "customer", "context_id": cid, "version": 1, "payload": c}).status_code == 200
    for tid, t in triggers.items():
        assert client.post("/v1/context", json={"scope": "trigger", "context_id": tid, "version": 1, "payload": t}).status_code == 200

    health = client.get("/v1/healthz").json()
    assert health["contexts_loaded"] == {"category": 5, "merchant": 50, "customer": 200, "trigger": 100}

    # Pushing 50 triggers in one tick must be capped at 20 actions
    all_tids = list(triggers.keys())[:50]
    r_tick = client.post("/v1/tick", json={"now": "2026-04-26T10:35:00Z", "available_triggers": all_tids})
    assert r_tick.status_code == 200
    actions = r_tick.json()["actions"]
    assert 1 <= len(actions) <= 20

    # Re-ticking the exact same triggers must suppress duplicates
    r_tick_repeat = client.post("/v1/tick", json={"now": "2026-04-26T10:40:00Z", "available_triggers": [a["trigger_id"] for a in actions]})
    assert r_tick_repeat.status_code == 200
    assert r_tick_repeat.json()["actions"] == []

    # Customer without consent (c_015_anonymous_for_m010) must be blocked by consent gate
    no_consent_trg = {
        "id": "trg_no_consent_test",
        "scope": "customer",
        "kind": "recall_due",
        "source": "internal",
        "merchant_id": "m_010_sunrisepharm_pharmacy_lucknow",
        "customer_id": "c_015_anonymous_for_m010",
        "payload": {"service_due": "checkup"},
        "urgency": 5,
        "suppression_key": "test:no_consent",
        "expires_at": "2026-12-31T00:00:00Z",
    }
    client.post("/v1/context", json={"scope": "trigger", "context_id": "trg_no_consent_test", "version": 1, "payload": no_consent_trg})
    r_nc = client.post("/v1/tick", json={"now": "2026-04-26T10:45:00Z", "available_triggers": ["trg_no_consent_test"]})
    assert r_nc.json()["actions"] == []


def test_adaptive_context_injection(client: TestClient) -> None:
    categories, merchants, _, _, _ = _load_expanded()
    dentist_cat = dict(categories["dentists"])
    client.post("/v1/context", json={"scope": "category", "context_id": "dentists", "version": 1, "payload": dentist_cat})
    client.post("/v1/context", json={"scope": "merchant", "context_id": "m_001_drmeera_dentist_delhi", "version": 1, "payload": merchants["m_001_drmeera_dentist_delhi"]})

    # Inject version 2 with new digest item and a new trigger referencing it
    new_digest_item = {
        "id": "d_2026W18_new_adaptive",
        "kind": "research",
        "title": "Laser desensitization cuts sensitivity 44% in 2 weeks",
        "source": "IJDR Nov 2026",
        "summary": "Clinical cohort of 850 patients showed 44% reduction in dentin hypersensitivity.",
    }
    dentist_cat_v2 = {**dentist_cat, "digest": [new_digest_item] + dentist_cat["digest"]}
    assert client.post("/v1/context", json={"scope": "category", "context_id": "dentists", "version": 2, "payload": dentist_cat_v2}).status_code == 200

    new_trg = {
        "id": "trg_adaptive_01",
        "scope": "merchant",
        "kind": "research_digest",
        "source": "external",
        "merchant_id": "m_001_drmeera_dentist_delhi",
        "customer_id": None,
        "payload": {"category": "dentists", "top_item_id": "d_2026W18_new_adaptive"},
        "urgency": 3,
        "suppression_key": "adaptive:2026W18",
        "expires_at": "2026-12-31T00:00:00Z",
    }
    assert client.post("/v1/context", json={"scope": "trigger", "context_id": "trg_adaptive_01", "version": 1, "payload": new_trg}).status_code == 200

    r = client.post("/v1/tick", json={"now": "2026-04-26T11:00:00Z", "available_triggers": ["trg_adaptive_01"]})
    actions = r.json()["actions"]
    assert len(actions) == 1
    assert "IJDR Nov 2026" in actions[0]["body"]
    assert "44%" in actions[0]["body"]


def test_replay_scenarios(client: TestClient) -> None:
    categories, merchants, _, _, _ = _load_expanded()
    client.post("/v1/context", json={"scope": "category", "context_id": "dentists", "version": 1, "payload": categories["dentists"]})
    client.post("/v1/context", json={"scope": "merchant", "context_id": "m_001_drmeera_dentist_delhi", "version": 1, "payload": merchants["m_001_drmeera_dentist_delhi"]})

    # 1. Auto-reply hell (both same conversation and judge_simulator's conv_auto_1..4 pattern)
    auto_msg = "Thank you for contacting us! Our team will respond shortly."
    r1 = client.post("/v1/reply", json={"conversation_id": "conv_auto_1", "merchant_id": "m_001_drmeera_dentist_delhi", "from_role": "merchant", "message": auto_msg, "received_at": "2026-04-26T10:42:00Z", "turn_number": 2}).json()
    assert r1["action"] == "send"
    r2 = client.post("/v1/reply", json={"conversation_id": "conv_auto_2", "merchant_id": "m_001_drmeera_dentist_delhi", "from_role": "merchant", "message": auto_msg, "received_at": "2026-04-26T10:43:00Z", "turn_number": 3}).json()
    assert r2["action"] == "wait"
    r3 = client.post("/v1/reply", json={"conversation_id": "conv_auto_3", "merchant_id": "m_001_drmeera_dentist_delhi", "from_role": "merchant", "message": auto_msg, "received_at": "2026-04-26T10:44:00Z", "turn_number": 4}).json()
    assert r3["action"] == "end"

    # 2. Intent transition -> action words present, zero qualifying phrases
    r_intent = client.post("/v1/reply", json={"conversation_id": "conv_intent_1", "merchant_id": "m_001_drmeera_dentist_delhi", "from_role": "merchant", "message": "Ok lets do it. Whats next?", "received_at": "2026-04-26T10:45:00Z", "turn_number": 2}).json()
    assert r_intent["action"] == "send"
    body_low = r_intent["body"].lower()
    assert any(w in body_low for w in ("done", "sending", "draft", "here", "confirm", "proceed", "next"))
    assert not any(w in body_low for w in ("would you", "do you", "can you tell", "what if", "how about"))

    # 3. Curveball (GST filing) -> polite decline + redirect on-mission
    r_curve = client.post("/v1/reply", json={"conversation_id": "conv_curve_1", "merchant_id": "m_001_drmeera_dentist_delhi", "from_role": "merchant", "message": "Btw can you also help me with my GST filing this month?", "received_at": "2026-04-26T10:46:00Z", "turn_number": 2}).json()
    assert r_curve["action"] == "send"
    assert "can't assist" in r_curve["body"].lower() or "external" in r_curve["body"].lower()

    # 4. Hostile -> ends immediately and suppresses merchant
    r_hostile = client.post("/v1/reply", json={"conversation_id": "conv_hostile", "merchant_id": "m_001_drmeera_dentist_delhi", "from_role": "merchant", "message": "Stop messaging me. This is useless spam.", "received_at": "2026-04-26T10:47:00Z", "turn_number": 2}).json()
    assert r_hostile["action"] == "end"
