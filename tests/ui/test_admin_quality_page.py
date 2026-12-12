"""Phase 5: the admin AI usage page shows production quality (latency, intents, drift, gaps)."""

from __future__ import annotations

from collections.abc import Callable

from streamlit.testing.v1 import AppTest

from netracare.llm.providers import FakeProvider
from tests.fixtures_api import ADMIN
from tests.llm_helpers import ChatScript, answer_json, route_json

UI = Callable[[str | None], AppTest]


def test_ai_quality_section_renders(ui: UI, use_llm: Callable[..., FakeProvider]) -> None:
    script = ChatScript()
    script.router.append(route_json("faq_rag", "Is there parking?"))
    script.answer.append(answer_json("Basement parking is available [1].", [1]))
    use_llm(script)
    visitor = ui(None)
    visitor.switch_page("app_pages/chat.py").run()
    visitor.chat_input(key="chat_input").set_value("is there parking?").run()
    assert not visitor.exception, visitor.exception

    at = ui(ADMIN)
    at.switch_page("app_pages/admin_llm_usage.py").run()
    assert not at.exception, at.exception
    assert "Quality in production" in [h.value for h in at.subheader]
    labels = [m.label for m in at.metric]
    assert {"Conversations", "Cost / conversation", "Emergencies", "Refusals", "Handoffs"} <= set(
        labels
    )
    assert any("Drift vs the golden router set" in m.value for m in at.markdown)
    assert any("Opik project" in c.value for c in at.caption)
