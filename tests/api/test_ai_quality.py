"""Admin AI usage & quality (Phase 5): latency, cost per conversation, intents, safety counts,
drift and redacted KB gaps from real chat traffic; admin only."""

from __future__ import annotations

from collections.abc import Callable

from fastapi.testclient import TestClient

from netracare.llm.providers import FakeProvider
from tests.fixtures_api import Headers
from tests.llm_helpers import ChatScript, answer_json, route_json


def _chat(client: TestClient, *texts: str) -> None:
    r = client.post("/chat/sessions")
    sid, tok = r.json()["id"], {"X-Chat-Token": r.json()["session_token"]}
    for text in texts:
        assert (
            client.post(
                f"/chat/sessions/{sid}/messages", json={"text": text}, headers=tok
            ).status_code
            == 200
        )


def test_ai_quality_from_chat_traffic(
    client: TestClient, use_llm: Callable[..., FakeProvider], admin_headers: Headers
) -> None:
    script = ChatScript()
    script.router.append(route_json("faq_rag", "Is there parking?"))
    script.answer.append(answer_json("Basement parking is available [1].", [1]))
    script.router.append(route_json("faq_rag", "Do you sell lens cases? call 9876543210"))
    script.answer.append(answer_json("I don't have that.", [], answerable=False))
    use_llm(script)
    _chat(client, "is there parking?", "do you sell lens cases? my number is 9876543210")
    _chat(client, "bleach splashed in my eye")
    r = client.get("/admin/ai-quality?days=7", headers=admin_headers)
    assert r.status_code == 200, r.text
    q = r.json()
    assert q["conversations"] == 2 and q["cost_per_conversation_mean"] > 0
    assert q["llm"]["chat_router"]["calls"] == 2 and q["llm"]["chat_router"]["p95_ms"] >= 0
    assert q["intents"]["faq_rag"] == 2 and q["intents"]["emergency"] == 1
    assert q["emergencies"] == 1 and q["refusals"] >= 1
    assert q["drift_status"].startswith("too little traffic")
    (gap,) = q["kb_gaps"]
    assert "lens cases" in gap["question"] and "9876543210" not in r.text
    assert q["opik_project"]


def test_ai_quality_admin_only(
    client: TestClient, patient_headers: Headers, admin_headers: Headers
) -> None:
    assert client.get("/admin/ai-quality", headers=patient_headers).status_code == 403
    assert client.get("/admin/ai-quality").status_code == 401
    assert client.get("/admin/ai-quality?days=0", headers=admin_headers).status_code == 422
    empty = client.get("/admin/ai-quality", headers=admin_headers).json()
    assert empty["conversations"] == 0 and empty["drift_status"] == "no traffic"
