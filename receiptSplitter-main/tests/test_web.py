import base64
import io
from pathlib import Path

import pytest
from PIL import Image
from starlette.testclient import TestClient

from receiptsplitter import web


def test_web_ui_and_text_split_flow() -> None:
    client = TestClient(web.app)

    home = client.get("/")
    assert home.status_code == 200
    assert "Receipt Splitter" in home.text

    static_js = client.get("/static/app.js")
    assert static_js.status_code == 200

    parsed = client.post(
        "/api/parse-text",
        json={
            "text": "Coffee 4.50\nBagel 3.50\nSubtotal 8.00\nTax 0.80\nTotal 8.80",
            "tax_included": False,
        },
    )
    assert parsed.status_code == 200
    payload = parsed.json()
    session_id = payload["session_id"]
    assert len(payload["rows"]) == 2
    assert payload["validation"]["ok"] is True

    assigned = client.post(
        "/api/assign",
        json={"session_id": session_id, "assignments": {"0": "Alex", "1": "Sam"}},
    )
    assert assigned.status_code == 200
    split_data = assigned.json()
    assert split_data["ready"] is True
    assert split_data["per_person"]["Alex"]["total"] == 4.95
    assert split_data["per_person"]["Sam"]["total"] == 3.85

    corrected = client.post(
        "/api/correct",
        json={"session_id": session_id, "item_id": 0, "line_total": "4.50", "tax_applies": False},
    )
    assert corrected.status_code == 200
    assert corrected.json()["per_person"]["Sam"]["tax"] == 0.80

    reset = client.post("/api/reset", json={"session_id": session_id})
    assert reset.status_code == 200
    assert reset.json()["rows"] == []


def test_web_weighted_shares_extras_and_people_management() -> None:
    client = TestClient(web.app)
    parsed = client.post(
        "/api/parse-text",
        json={"text": "Pizza ₹300.00\nTotal ₹300.00", "tax_included": True},
    ).json()
    sid = parsed["session_id"]
    assert parsed["extras"]["currency"] == "₹"

    added = client.post(
        "/api/add-row",
        json={"session_id": sid, "item": "Soda", "quantity": 2, "line_total": "100.00"},
    )
    assert added.status_code == 200
    assert len(added.json()["rows"]) == 2

    # Switch to Qty * Unit Price mode and update Soda qty to 3 (unit_price=50 -> 150.00)
    mode_resp = client.post(
        "/api/extras",
        json={
            "session_id": sid,
            "qty_mode": "unit",
            "tip_mode": "percent",
            "tip_value": "10",
            "discount_mode": "flat",
            "discount_value": "15",
        },
    )
    assert mode_resp.status_code == 200

    updated = client.post(
        "/api/correct",
        json={"session_id": sid, "item_id": 1, "quantity": 3, "unit_price": "50.00"},
    )
    assert updated.status_code == 200
    assert updated.json()["rows"][1]["line_total"] == 150.0

    # Weighted shares: Pizza 2:1 between Alex and Sam
    shared = client.post(
        "/api/set-shares",
        json={"session_id": sid, "item_id": 0, "shares": {"Alex": 2, "Sam": 1}},
    )
    assert shared.status_code == 200
    assert shared.json()["per_person"]["Alex"]["subtotal"] == 200.0
    assert shared.json()["per_person"]["Sam"]["subtotal"] == 100.0

    renamed = client.post(
        "/api/rename-person",
        json={"session_id": sid, "old_name": "Sam", "new_name": "Taylor"},
    )
    assert renamed.status_code == 200
    assert "Taylor" in renamed.json()["per_person"]
    assert "Sam" not in renamed.json()["per_person"]

    removed = client.post("/api/remove-person", json={"session_id": sid, "name": "Taylor"})
    assert removed.status_code == 200
    assert "Taylor" not in removed.json()["per_person"]

    deleted = client.post("/api/delete-row", json={"session_id": sid, "item_id": 1})
    assert deleted.status_code == 200
    assert len(deleted.json()["rows"]) == 1

    restored = client.post("/api/restore", json={"session_id": sid, "snapshot": parsed})
    assert restored.status_code == 200
    assert len(restored.json()["rows"]) == 1


def test_web_image_upload_uses_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_extract(_path: Path) -> list[str]:
        return ["Tea 2.00", "TOTAL 2.00"]

    monkeypatch.setattr(web, "_extract_with_limits", fake_extract)

    buf = io.BytesIO()
    Image.new("RGB", (32, 32), "white").save(buf, format="PNG")
    data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    client = TestClient(web.app)
    response = client.post(
        "/api/parse-image",
        json={"filename": "receipt.png", "data_url": data_url, "tax_included": True},
    )
    assert response.status_code == 200
    body = response.json()
    assert len(body["rows"]) == 1
    assert body["rows"][0]["item"] == "Tea"
    assert body["validation"]["ok"] is True


def test_web_ai_split_endpoint() -> None:
    client = TestClient(web.app)
    parsed = client.post(
        "/api/parse-text",
        json={
            "text": "Margherita Pizza 14.00\nGarlic Bread 6.00\nTotal 20.00",
            "tax_included": True,
        },
    ).json()
    sid = parsed["session_id"]

    ai_resp = client.post(
        "/api/ai-split",
        json={
            "session_id": sid,
            "people": ["Alex", "Sam"],
            "prompt": "Alex had pizza, split starters evenly, add 10% tip, Sam paid",
        },
    )
    assert ai_resp.status_code == 200
    data = ai_resp.json()
    assert data["mode"] == "local-prototype"
    assert data["proposed_assignments"]["0"] == {"Alex": 1}
    assert data["proposed_assignments"]["1"] == {"Alex": 1, "Sam": 1}
    assert data["proposed_extras"]["tip_value"] == 10.0
    assert data["proposed_extras"]["paid_by"] == "Sam"

