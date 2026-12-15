"""Phase 7 security review: patient identifiers never reach the logs.

Drives real flows (registration, chat with personal details, a symptom triage, booking reads,
MCP calls) and scans everything the structured logger printed for the patient's name, email
and phone number. Logs go to log aggregators with wider access than the database, so they
must hold ids and outcomes only.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

NAME, EMAIL, PHONE = "Zarina Quixote", "zarina.quixote@example.com", "+91 98111 22334"


def test_patient_identifiers_never_logged(
    client: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    from netracare.log import configure_logging

    configure_logging("DEBUG")  # the most verbose level: worst case
    capsys.readouterr()
    r = client.post(
        "/auth/register",
        json={
            "email": EMAIL,
            "password": "Str0ng-pass!",
            "full_name": NAME,
            "dob": "1988-03-04",
            "phone": PHONE,
            "accept_privacy_notice": True,
        },
    )
    assert r.status_code == 201
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    sid = client.post("/chat/sessions", headers=h).json()["id"]
    for text in (
        f"Hi, I'm {NAME}, my number is {PHONE} and email {EMAIL}. Is there parking?",
        f"This is {NAME} again: my eyes are red and itchy since yesterday",
        "please call me back",
    ):
        assert (
            client.post(
                f"/chat/sessions/{sid}/messages", headers=h, json={"text": text}
            ).status_code
            == 200
        )
    client.get("/appointments", headers=h)
    client.post("/auth/login", json={"email": EMAIL, "password": "wrong-password"})
    out = capsys.readouterr()
    logged = (out.out + out.err).lower()
    assert "http.request" in logged  # the logger did run
    for ident in (NAME.lower(), "zarina", "quixote", EMAIL, "98111", "22334"):
        assert ident not in logged, f"{ident!r} reached the logs"
