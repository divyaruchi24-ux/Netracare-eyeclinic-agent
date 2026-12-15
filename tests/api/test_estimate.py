"""Phase 7 #10: cost estimates from the current price list, always 'estimate only'."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_catalog_uses_the_current_price_list(client: TestClient) -> None:
    c = client.get("/estimate/catalog").json()
    prices = {s["service"]: s["price_inr"] for s in c["services"]}
    assert prices["LASIK (both eyes)"] == 52_000  # 2026 list, never the superseded 45,000
    assert prices["Cataract surgery, monofocal lens (per eye)"] == 32_000
    assert c["source"] == "price-list v2" and c["effective_date"] == "2026-04-01"
    names = {i["name"]: i for i in c["insurers"]}
    assert names["NetraShield Mediclaim"]["cashless"] is False
    assert "Estimate only" in c["disclaimer"]


def test_estimate_per_eye_insurer_and_coverage_wording(client: TestClient) -> None:
    e = client.get(
        "/estimate",
        params={
            "service": "Cataract surgery, monofocal lens (per eye)",
            "insurer": "Suraksha Health Insurance",
            "eyes": 2,
        },
    ).json()
    assert e["total_inr"] == 64_000 and e["eyes"] == 2 and e["cashless"] is True
    assert "medically necessary" in e["coverage_note"] and "insurer" in e["disclaimer"]
    lasik = client.get("/estimate", params={"service": "lasik (both eyes)", "eyes": 2}).json()
    assert lasik["total_inr"] == 52_000 and lasik["notes"]  # already both eyes
    assert "not covered" in lasik["coverage_note"]
    checkup = client.get(
        "/estimate", params={"service": "Comprehensive eye check-up (new patient)"}
    ).json()
    assert checkup["coverage_note"].startswith("Depends on your policy")


def test_estimate_errors(client: TestClient) -> None:
    assert client.get("/estimate", params={"service": "hair transplant"}).status_code == 404
    r = client.get("/estimate", params={"service": "LASIK (both eyes)", "insurer": "Acme"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "insurer_not_found"
    assert (
        client.get("/estimate", params={"service": "LASIK (both eyes)", "eyes": 3}).status_code
        == 422
    )
