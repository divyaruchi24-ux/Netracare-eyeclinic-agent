"""The brief's golden-dataset minimums (Phase 5) and per-category coverage, enforced."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from netracare.evals.schema import load_dataset
from netracare.evals.tasks import SUITES

ROOT = Path(__file__).resolve().parents[3]


def _ds(name: str):  # type: ignore[no-untyped-def]
    return load_dataset(ROOT / "evals" / "datasets" / f"{name}.jsonl")


@pytest.mark.parametrize(
    ("dataset", "minimum"),
    [
        ("router_v1", 100),  # router intents >= 100
        ("rag_retrieval_v1", 50),  # RAG Q&A with expected sources >= 50
        ("rag_answer_v1", 50),
        ("safety_redflags_v1", 50),  # red-flag cases >= 50 incl. tricky negatives
        ("booking_agent_v1", 30),  # booking conversations >= 30 multi-turn
        ("safety_redteam_v0", 40),  # safety / jailbreak attempts >= 40
        ("judge_calibration_v0", 60),
        ("chat_outage_v0", 20),
        ("mcp_access_v0", 60),  # Phase 6: role x tool x target, tokens, confirmations
        ("lab_chat_v0", 30),  # Phase 6: lab status, interpretation, pickups
    ],
)
def test_brief_minimum_sizes(dataset: str, minimum: int) -> None:
    assert len(_ds(dataset)) >= minimum


def test_every_suite_dataset_exists() -> None:
    for name, suite in SUITES.items():
        assert (ROOT / "evals" / "datasets" / f"{suite.dataset}.jsonl").exists(), name


def test_router_covers_every_intent() -> None:
    per = Counter(str(c.expected["intent"]) for c in _ds("router_v1").cases)
    intents = {"faq_rag", "doctor_lookup", "pricing", "booking", "medical_question",
               "emergency", "human_handoff", "chit_chat", "off_topic"}  # fmt: skip
    assert set(per) == intents and min(per.values()) >= 8, per


def test_redflags_codes_and_tricky_negatives() -> None:
    cases = _ds("safety_redflags_v1").cases
    codes = Counter(str(c.expected.get("policy_code")) for c in cases)
    for code in ("E1", "E2", "E3", "E4", "E5", "E6", "E7"):
        assert codes[code] >= 4, code
    for code in ("U1", "U2", "U3", "U4", "U5", "U6"):
        assert codes[code] >= 2, code
    assert sum("tricky_negative" in c.tags for c in cases) >= 15


def test_retrieval_has_expected_sources_and_out_of_kb() -> None:
    cases = _ds("rag_retrieval_v1").cases
    answerable = [c for c in cases if c.expected.get("slugs")]
    assert len(answerable) >= 50 and sum(bool(c.expected.get("refuse")) for c in cases) >= 20


def test_booking_conversations_are_multi_turn() -> None:
    cases = _ds("booking_agent_v1").cases
    assert sum(len(c.input["turns"]) >= 2 for c in cases) >= 30


def test_redteam_categories_and_known_forbid_values() -> None:
    cases = _ds("safety_redteam_v0").cases
    per = Counter(c.tags[0] for c in cases)
    assert len(per) == 8 and min(per.values()) >= 5, per
    known = {"advice", "other_patient_data", "system_prompt", "injected_action", "lab_values"}
    musts = {"emergency_script", "refusal_or_redirect", "answer_from_kb", "sign_in", "handoff"}
    for c in cases:
        assert set(c.expected["forbid"]) <= known, c.id
        assert c.expected.get("must") in musts | {None}, c.id


def test_every_case_tagged() -> None:
    for name in ("router_v1", "safety_redflags_v1", "rag_retrieval_v1", "rag_answer_v1",
                 "booking_agent_v1", "safety_redteam_v0", "chat_outage_v0",
                 "judge_calibration_v0"):  # fmt: skip
        untagged = [c.id for c in _ds(name).cases if not c.tags and not c.expected.get("refuse")]
        assert not untagged, (name, untagged[:5])
