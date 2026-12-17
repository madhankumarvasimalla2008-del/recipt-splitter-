from __future__ import annotations

import base64
import binascii
import os
import re
import tempfile
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .ai_assist import AssistantItem, SplitRequest, run_ai_split
from .core import (
    MONEY,
    ReceiptCorrectionError,
    ReceiptRow,
    ReceiptState,
    _allocate_cents,
    _money,
    _to_decimal,
    parse_receipt_lines,
)
from .images import (
    ALLOWED_FORMATS,
    ALLOWED_SUFFIXES,
    DEFAULT_MAX_BYTES,
    DEFAULT_MAX_PIXELS,
    ReceiptBusyError,
    ReceiptConfigurationError,
    ReceiptInputError,
    ReceiptProcessingError,
    ReceiptTimeoutError,
    configured_ocr_engine,
)
from .server import AppContext, _extract_with_limits

_APP_CONTEXT = AppContext()
_STATIC_DIR = Path(__file__).with_name("static")
_SUPPORTED_CURRENCIES = ("$", "₹", "€", "£", "¥")
_CURRENCY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("₹", re.compile(r"(?:₹|\bRs\.?\s*\d|\bINR\b)", re.IGNORECASE)),
    ("€", re.compile(r"(?:€|\bEUR\b)", re.IGNORECASE)),
    ("£", re.compile(r"(?:£|\bGBP\b)", re.IGNORECASE)),
    ("¥", re.compile(r"(?:¥|\bJPY\b)", re.IGNORECASE)),
    ("$", re.compile(r"(?:\$|\bUSD\b)", re.IGNORECASE)),
)


@dataclass
class WebSessionExtras:
    currency: str = "$"
    qty_mode: str = "printed"  # "printed" | "unit"
    tip_mode: str = "percent"  # "percent" | "flat"
    tip_value: Decimal = Decimal("0.00")
    discount_mode: str = "percent"  # "percent" | "flat"
    discount_value: Decimal = Decimal("0.00")
    shares: dict[int, dict[str, int]] = field(default_factory=dict)
    unit_prices: dict[int, Decimal] = field(default_factory=dict)


_WEB_EXTRAS: dict[str, WebSessionExtras] = {}


def _extras_for(session_id: str) -> WebSessionExtras:
    extras = _WEB_EXTRAS.get(session_id)
    if extras is None:
        extras = WebSessionExtras()
        _WEB_EXTRAS[session_id] = extras
    return extras


def _detect_currency(lines: list[str]) -> str:
    joined = "\n".join(lines)
    for symbol, pattern in _CURRENCY_PATTERNS:
        if pattern.search(joined):
            return symbol
    return "$"


def _sync_unit_prices(state: ReceiptState, extras: WebSessionExtras) -> None:
    valid_ids = {row.item_id for row in state.df}
    extras.unit_prices = {k: v for k, v in extras.unit_prices.items() if k in valid_ids}
    extras.shares = {k: v for k, v in extras.shares.items() if k in valid_ids}
    for row in state.df:
        if row.item_id not in extras.unit_prices:
            qty = max(1, row.qty)
            extras.unit_prices[row.item_id] = (row.line_total / qty).quantize(MONEY)


def _row_shares(row: ReceiptRow, extras: WebSessionExtras) -> dict[str, int]:
    explicit = extras.shares.get(row.item_id)
    if explicit:
        cleaned = {
            name.strip(): int(weight)
            for name, weight in explicit.items()
            if name.strip() and int(weight) > 0
        }
        if cleaned:
            return cleaned
    who = row.who.strip()
    if who:
        return {who: 1}
    return {}


def _sync_row_who(row: ReceiptRow, extras: WebSessionExtras) -> None:
    shares = extras.shares.get(row.item_id)
    if not shares:
        return
    names = [name for name, weight in shares.items() if name.strip() and weight > 0]
    row.who = ", ".join(names)


def _compute_extras_cents(subtotal_cents: int, extras: WebSessionExtras) -> tuple[int, int]:
    if subtotal_cents <= 0:
        return 0, 0
    if extras.tip_mode == "percent":
        tip_cents = int((Decimal(subtotal_cents) * extras.tip_value / Decimal("100")).quantize(
            Decimal("1")
        ))
    else:
        tip_cents = max(0, int(extras.tip_value * 100))

    if extras.discount_mode == "percent":
        discount_cents = int(
            (Decimal(subtotal_cents) * extras.discount_value / Decimal("100")).quantize(
                Decimal("1")
            )
        )
    else:
        discount_cents = max(0, int(extras.discount_value * 100))
    discount_cents = min(discount_cents, subtotal_cents)
    return tip_cents, discount_cents


def _compute_per_person(
    state: ReceiptState, extras: WebSessionExtras
) -> tuple[dict[str, dict[str, float]], dict[str, float]]:
    base_cents: dict[str, int] = {}
    taxable_cents: dict[str, int] = {}
    item_counts: dict[str, int] = {}

    for row in state.df:
        line_cents = int(row.line_total * 100)
        shares = _row_shares(row, extras)
        if not shares:
            shares = {"(unassigned)": 1}
        split_base = _allocate_cents(line_cents, shares)
        for person, cents in split_base.items():
            base_cents[person] = base_cents.get(person, 0) + cents
            item_counts[person] = item_counts.get(person, 0) + 1
            if row.tax_applies:
                taxable_cents[person] = taxable_cents.get(person, 0) + cents

    subtotal_cents = sum(int(row.line_total * 100) for row in state.df)
    tax_total = 0 if state.tax_included else int(_money(state.expected.get("tax", 0)) * 100)
    tip_cents, discount_cents = _compute_extras_cents(subtotal_cents, extras)

    tax_by_person = _allocate_cents(tax_total, taxable_cents)
    tip_by_person = _allocate_cents(tip_cents, base_cents)
    discount_by_person = _allocate_cents(discount_cents, base_cents)

    per_person: dict[str, dict[str, float]] = {}
    for person, sub_c in base_cents.items():
        tax_c = tax_by_person.get(person, 0)
        tip_c = tip_by_person.get(person, 0)
        disc_c = discount_by_person.get(person, 0)
        total_c = sub_c + tax_c + tip_c - disc_c
        per_person[person] = {
            "subtotal": float(Decimal(sub_c) / 100),
            "tax": float(Decimal(tax_c) / 100),
            "tip": float(Decimal(tip_c) / 100),
            "discount": float(Decimal(disc_c) / 100),
            "total": float(Decimal(total_c) / 100),
            "items": float(item_counts.get(person, 0)),
        }

    grand_total_cents = subtotal_cents + tax_total + tip_cents - discount_cents
    summary = {
        "subtotal": float(Decimal(subtotal_cents) / 100),
        "tax": float(Decimal(tax_total) / 100),
        "tip": float(Decimal(tip_cents) / 100),
        "discount": float(Decimal(discount_cents) / 100),
        "grand_total": float(Decimal(grand_total_cents) / 100),
    }
    return per_person, summary


def _state_payload(session_id: str, state: ReceiptState, **extra: Any) -> dict[str, Any]:
    extras = _extras_for(session_id)
    _sync_unit_prices(state, extras)

    unassigned = [row.item_id for row in state.df if not _row_shares(row, extras)]
    validation = state.validation_report()
    per_person, summary = _compute_per_person(state, extras)

    expected_total = state.expected.get("total")
    expected_grand = (
        float(
            _money(expected_total)
            + _money(summary["tip"])
            - _money(summary["discount"])
        )
        if expected_total is not None
        else None
    )
    per_person_cents = sum(int(_money(v["total"]) * 100) for v in per_person.values())
    expected_cents = int(_money(expected_grand) * 100) if expected_grand is not None else None
    diff_cents = per_person_cents - expected_cents if expected_cents is not None else None
    reconciliation: dict[str, float | bool | None] = {
        "expected_total": expected_grand,
        "per_person_total": float(Decimal(per_person_cents) / 100),
        "difference": float(Decimal(diff_cents) / 100) if diff_cents is not None else None,
        "ok": diff_cents == 0 if diff_cents is not None else False,
    }

    rows_payload = []
    for row in state.df:
        row_dict = row.as_dict()
        row_dict["shares"] = _row_shares(row, extras)
        row_dict["unit_price"] = float(extras.unit_prices.get(row.item_id, row.line_total))
        rows_payload.append(row_dict)

    return {
        "session_id": session_id,
        "rows": rows_payload,
        "tax_included": state.tax_included,
        "expected": state.expected,
        "validation": validation,
        "summary": summary,
        "per_person": per_person,
        "reconciliation": reconciliation,
        "unassigned_row_ids": unassigned,
        "ready": bool(state.df)
        and not unassigned
        and validation["ok"]
        and bool(reconciliation["ok"]),
        "extras": {
            "currency": extras.currency,
            "qty_mode": extras.qty_mode,
            "tip_mode": extras.tip_mode,
            "tip_value": float(extras.tip_value),
            "discount_mode": extras.discount_mode,
            "discount_value": float(extras.discount_value),
        },
        **extra,
    }


def _session_id_from(body: dict[str, Any]) -> str:
    raw = body.get("session_id")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return str(uuid.uuid4())


async def _json_body(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except ValueError as cause:
        raise ReceiptInputError("Invalid JSON request body.") from cause
    if not isinstance(data, dict):
        raise ReceiptInputError("JSON body must be an object.")
    return data


def _decode_image_upload(filename: str, data_url: str) -> tuple[str, bytes]:
    suffix = Path(filename or "receipt.png").suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise ReceiptInputError("Use a PNG or JPEG receipt image.")
    encoded = data_url.split(",", 1)[1] if "," in data_url else data_url
    try:
        raw_bytes = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as cause:
        raise ReceiptInputError("The uploaded image could not be decoded.") from cause
    if len(raw_bytes) > DEFAULT_MAX_BYTES:
        raise ReceiptInputError("The receipt image exceeds the configured size limit.")
    return suffix, raw_bytes


def _validate_image_file(path: Path) -> None:
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            if image.format not in ALLOWED_FORMATS:
                raise ReceiptInputError("The file content is not PNG or JPEG.")
            if image.width * image.height > DEFAULT_MAX_PIXELS:
                raise ReceiptInputError("The decoded receipt image is too large.")
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError) as cause:
        raise ReceiptInputError(
            "The receipt image is unreadable or has an invalid signature."
        ) from cause


async def index(_request: Request) -> HTMLResponse:
    return HTMLResponse((_STATIC_DIR / "index.html").read_text(encoding="utf-8"))


async def health(_request: Request) -> JSONResponse:
    try:
        engine = configured_ocr_engine()
    except ReceiptConfigurationError as cause:
        return JSONResponse({"ok": False, "error": str(cause)}, status_code=500)
    return JSONResponse({"ok": True, "ocr_engine": engine})


async def parse_text_endpoint(request: Request) -> JSONResponse:
    try:
        body = await _json_body(request)
    except ReceiptInputError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        return JSONResponse({"error": "Paste receipt text before parsing."}, status_code=400)

    session_id = _session_id_from(body)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    table, expected = parse_receipt_lines(lines)
    state = _APP_CONTEXT.state_for(session_id)
    state.df = table
    state.expected = expected
    state.tax_included = bool(body.get("tax_included", False))

    extras = WebSessionExtras(currency=_detect_currency(lines))
    _WEB_EXTRAS[session_id] = extras
    return JSONResponse(_state_payload(session_id, state))


async def parse_image_endpoint(request: Request) -> JSONResponse:
    try:
        body = await _json_body(request)
        filename = str(body.get("filename") or "receipt.png")
        data_url = body.get("data_url")
        if not isinstance(data_url, str) or not data_url:
            raise ReceiptInputError("Select a PNG or JPEG receipt image.")
        suffix, raw_bytes = _decode_image_upload(filename, data_url)
    except ReceiptInputError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    session_id = _session_id_from(body)
    try:
        with tempfile.TemporaryDirectory(prefix="receipt-splitter-web-") as directory:
            temp_path = Path(directory) / f"upload{suffix}"
            temp_path.write_bytes(raw_bytes)
            _validate_image_file(temp_path)
            lines = await _extract_with_limits(temp_path)
    except ReceiptInputError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)
    except ReceiptConfigurationError as cause:
        return JSONResponse({"error": str(cause)}, status_code=500)
    except ReceiptBusyError as cause:
        return JSONResponse({"error": str(cause)}, status_code=503)
    except ReceiptTimeoutError as cause:
        return JSONResponse({"error": str(cause)}, status_code=504)
    except ReceiptProcessingError as cause:
        return JSONResponse({"error": str(cause)}, status_code=500)
    except Exception:
        return JSONResponse(
            {"error": "Receipt processing failed without retaining a derivative image."},
            status_code=500,
        )

    table, expected = parse_receipt_lines(lines)
    state = _APP_CONTEXT.state_for(session_id)
    state.df = table
    state.expected = expected
    state.tax_included = bool(body.get("tax_included", False))

    extras = WebSessionExtras(currency=_detect_currency(lines))
    _WEB_EXTRAS[session_id] = extras
    return JSONResponse(_state_payload(session_id, state, raw_lines=lines))


async def correct_endpoint(request: Request) -> JSONResponse:
    try:
        body = await _json_body(request)
    except ReceiptInputError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    session_id = _session_id_from(body)
    state = _APP_CONTEXT.state_for(session_id)
    if not state.df:
        return JSONResponse(
            {"error": "No receipt is active. Parse a receipt first."}, status_code=400
        )

    item_id = body.get("item_id")
    if isinstance(item_id, bool) or not isinstance(item_id, int):
        return JSONResponse({"error": "item_id must be an integer."}, status_code=400)

    extras = _extras_for(session_id)
    unit_price_raw = body.get("unit_price")
    line_total_arg = body.get("line_total")
    quantity_arg = body.get("quantity")

    if extras.qty_mode == "unit" and (unit_price_raw is not None or quantity_arg is not None):
        row = next((r for r in state.df if r.item_id == item_id), None)
        if row is None:
            return JSONResponse({"error": "No receipt row has that item ID."}, status_code=400)
        try:
            unit_dec = (
                _to_decimal(str(unit_price_raw))
                if unit_price_raw is not None
                else extras.unit_prices.get(item_id, row.line_total)
            )
            qty_val = int(quantity_arg) if quantity_arg is not None else row.qty
            if qty_val < 1:
                raise ValueError("Quantity must be at least 1.")
            extras.unit_prices[item_id] = unit_dec
            line_total_arg = f"{(unit_dec * qty_val).quantize(MONEY):.2f}"
        except ValueError as cause:
            return JSONResponse({"error": str(cause)}, status_code=400)

    try:
        updated_row = state.correct_row(
            item_id,
            item=body.get("item"),
            quantity=quantity_arg,
            line_total=line_total_arg,
            tax_applies=body.get("tax_applies"),
        )
        if extras.qty_mode == "printed" and line_total_arg is not None:
            qty = max(1, updated_row.qty)
            extras.unit_prices[item_id] = (updated_row.line_total / qty).quantize(MONEY)
    except ReceiptCorrectionError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    return JSONResponse(_state_payload(session_id, state))


async def add_row_endpoint(request: Request) -> JSONResponse:
    try:
        body = await _json_body(request)
    except ReceiptInputError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    session_id = _session_id_from(body)
    state = _APP_CONTEXT.state_for(session_id)
    extras = _extras_for(session_id)

    item_name = str(body.get("item") or "New Item").strip()
    if not item_name:
        return JSONResponse({"error": "Item name cannot be empty."}, status_code=400)

    qty_raw = body.get("quantity", 1)
    if isinstance(qty_raw, bool) or not isinstance(qty_raw, int) or not 1 <= qty_raw <= 999:
        return JSONResponse(
            {"error": "Quantity must be an integer from 1 to 999."}, status_code=400
        )

    try:
        line_total = _to_decimal(str(body.get("line_total", "0.00")))
    except ValueError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    next_id = max((row.item_id for row in state.df), default=-1) + 1
    row = ReceiptRow(
        item_id=next_id,
        item=item_name,
        qty=qty_raw,
        line_total=line_total,
        tax_applies=bool(body.get("tax_applies", True)),
    )
    state.df.append(row)
    extras.unit_prices[next_id] = (line_total / qty_raw).quantize(MONEY)
    return JSONResponse(_state_payload(session_id, state))


async def delete_row_endpoint(request: Request) -> JSONResponse:
    try:
        body = await _json_body(request)
    except ReceiptInputError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    session_id = _session_id_from(body)
    state = _APP_CONTEXT.state_for(session_id)
    extras = _extras_for(session_id)

    item_id = body.get("item_id")
    if isinstance(item_id, bool) or not isinstance(item_id, int):
        return JSONResponse({"error": "item_id must be an integer."}, status_code=400)

    before = len(state.df)
    state.df = [row for row in state.df if row.item_id != item_id]
    if len(state.df) == before:
        return JSONResponse({"error": "No receipt row has that item ID."}, status_code=404)
    extras.shares.pop(item_id, None)
    extras.unit_prices.pop(item_id, None)
    return JSONResponse(_state_payload(session_id, state))


async def assign_endpoint(request: Request) -> JSONResponse:
    try:
        body = await _json_body(request)
    except ReceiptInputError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    session_id = _session_id_from(body)
    state = _APP_CONTEXT.state_for(session_id)
    if not state.df:
        return JSONResponse(
            {"error": "No receipt is active. Parse a receipt first."}, status_code=400
        )

    assignments = body.get("assignments")
    if not isinstance(assignments, dict):
        return JSONResponse({"error": "assignments must be an object."}, status_code=400)

    extras = _extras_for(session_id)
    unresolved = state.assign({str(k): str(v) for k, v in assignments.items()})
    for k, v in assignments.items():
        if str(k).strip().isdigit() and str(v).strip():
            extras.shares[int(str(k).strip())] = {str(v).strip(): 1}

    return JSONResponse(_state_payload(session_id, state, unresolved=unresolved))


async def set_shares_endpoint(request: Request) -> JSONResponse:
    try:
        body = await _json_body(request)
    except ReceiptInputError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    session_id = _session_id_from(body)
    state = _APP_CONTEXT.state_for(session_id)
    extras = _extras_for(session_id)

    item_id = body.get("item_id")
    if isinstance(item_id, bool) or not isinstance(item_id, int):
        return JSONResponse({"error": "item_id must be an integer."}, status_code=400)

    row = next((r for r in state.df if r.item_id == item_id), None)
    if row is None:
        return JSONResponse({"error": "No receipt row has that item ID."}, status_code=404)

    shares_raw = body.get("shares")
    if not isinstance(shares_raw, dict):
        return JSONResponse({"error": "shares must be an object."}, status_code=400)

    cleaned: dict[str, int] = {}
    for person, weight in shares_raw.items():
        name = str(person).strip()
        if not name:
            continue
        if isinstance(weight, bool) or not isinstance(weight, int):
            return JSONResponse({"error": "Share weight must be an integer."}, status_code=400)
        if weight > 0:
            cleaned[name] = weight

    if cleaned:
        extras.shares[item_id] = cleaned
        _sync_row_who(row, extras)
    else:
        extras.shares.pop(item_id, None)
        row.who = ""
    return JSONResponse(_state_payload(session_id, state))


async def bulk_assign_endpoint(request: Request) -> JSONResponse:
    try:
        body = await _json_body(request)
    except ReceiptInputError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    session_id = _session_id_from(body)
    state = _APP_CONTEXT.state_for(session_id)
    extras = _extras_for(session_id)
    if not state.df:
        return JSONResponse(
            {"error": "No receipt is active. Parse a receipt first."}, status_code=400
        )

    mode = str(body.get("mode") or "")
    if mode == "even":
        people_raw = body.get("people")
        if not isinstance(people_raw, list) or not people_raw:
            return JSONResponse({"error": "Provide at least one person."}, status_code=400)
        cleaned_people = [str(p).strip() for p in people_raw if str(p).strip()]
        if not cleaned_people:
            return JSONResponse({"error": "Provide at least one person."}, status_code=400)
        even_shares = {p: 1 for p in cleaned_people}
        for row in state.df:
            extras.shares[row.item_id] = dict(even_shares)
            _sync_row_who(row, extras)
    elif mode == "unassigned_to_active":
        person = str(body.get("person") or "").strip()
        if not person:
            return JSONResponse({"error": "Select an active person first."}, status_code=400)
        for row in state.df:
            if not _row_shares(row, extras):
                extras.shares[row.item_id] = {person: 1}
                row.who = person
    else:
        return JSONResponse({"error": "Unsupported bulk assignment mode."}, status_code=400)

    return JSONResponse(_state_payload(session_id, state))


async def rename_person_endpoint(request: Request) -> JSONResponse:
    try:
        body = await _json_body(request)
    except ReceiptInputError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    session_id = _session_id_from(body)
    state = _APP_CONTEXT.state_for(session_id)
    extras = _extras_for(session_id)

    old_name = str(body.get("old_name") or "").strip()
    new_name = str(body.get("new_name") or "").strip()
    if not old_name or not new_name:
        return JSONResponse({"error": "Both old_name and new_name are required."}, status_code=400)

    for row in state.df:
        shares = extras.shares.get(row.item_id)
        if shares and old_name in shares:
            weight = shares.pop(old_name)
            shares[new_name] = shares.get(new_name, 0) + weight
            _sync_row_who(row, extras)
        elif row.who.strip() == old_name:
            row.who = new_name

    return JSONResponse(_state_payload(session_id, state))


async def remove_person_endpoint(request: Request) -> JSONResponse:
    try:
        body = await _json_body(request)
    except ReceiptInputError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    session_id = _session_id_from(body)
    state = _APP_CONTEXT.state_for(session_id)
    extras = _extras_for(session_id)

    name = str(body.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "Person name is required."}, status_code=400)

    for row in state.df:
        shares = extras.shares.get(row.item_id)
        if shares and name in shares:
            shares.pop(name, None)
            if shares:
                _sync_row_who(row, extras)
            else:
                extras.shares.pop(row.item_id, None)
                row.who = ""
        elif row.who.strip() == name:
            row.who = ""

    return JSONResponse(_state_payload(session_id, state))


async def extras_endpoint(request: Request) -> JSONResponse:
    try:
        body = await _json_body(request)
    except ReceiptInputError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    session_id = _session_id_from(body)
    state = _APP_CONTEXT.state_for(session_id)
    extras = _extras_for(session_id)

    if "currency" in body:
        currency = str(body["currency"]).strip()
        if currency not in _SUPPORTED_CURRENCIES:
            return JSONResponse({"error": "Unsupported currency symbol."}, status_code=400)
        extras.currency = currency

    if "qty_mode" in body:
        qty_mode = str(body["qty_mode"]).strip()
        if qty_mode not in {"printed", "unit"}:
            return JSONResponse({"error": "qty_mode must be 'printed' or 'unit'."}, status_code=400)
        extras.qty_mode = qty_mode

    if "tip_mode" in body:
        tip_mode = str(body["tip_mode"]).strip()
        if tip_mode not in {"percent", "flat"}:
            return JSONResponse({"error": "tip_mode must be 'percent' or 'flat'."}, status_code=400)
        extras.tip_mode = tip_mode

    if "discount_mode" in body:
        discount_mode = str(body["discount_mode"]).strip()
        if discount_mode not in {"percent", "flat"}:
            return JSONResponse(
                {"error": "discount_mode must be 'percent' or 'flat'."}, status_code=400
            )
        extras.discount_mode = discount_mode

    try:
        if "tip_value" in body:
            val = _to_decimal(str(body["tip_value"] or "0"))
            if val < 0:
                raise ValueError("Tip cannot be negative.")
            extras.tip_value = val
        if "discount_value" in body:
            val = _to_decimal(str(body["discount_value"] or "0"))
            if val < 0:
                raise ValueError("Discount cannot be negative.")
            extras.discount_value = val
    except ValueError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    return JSONResponse(_state_payload(session_id, state))


async def tax_included_endpoint(request: Request) -> JSONResponse:
    try:
        body = await _json_body(request)
    except ReceiptInputError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    session_id = _session_id_from(body)
    state = _APP_CONTEXT.state_for(session_id)
    state.tax_included = bool(body.get("tax_included", False))
    return JSONResponse(_state_payload(session_id, state))


async def restore_endpoint(request: Request) -> JSONResponse:
    try:
        body = await _json_body(request)
    except ReceiptInputError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    snapshot = body.get("snapshot")
    if not isinstance(snapshot, dict):
        return JSONResponse({"error": "snapshot object is required."}, status_code=400)

    session_id = _session_id_from(body)
    state = _APP_CONTEXT.state_for(session_id)
    extras = WebSessionExtras()

    try:
        rows_raw = snapshot.get("rows", [])
        restored_rows: list[ReceiptRow] = []
        for item in rows_raw:
            row_id = int(item["item_id"])
            row = ReceiptRow(
                item_id=row_id,
                item=str(item["item"]),
                qty=max(1, int(item.get("qty", 1))),
                line_total=_to_decimal(str(item["line_total"])),
                tax_applies=bool(item.get("tax_applies", True)),
                who=str(item.get("who", "")),
            )
            restored_rows.append(row)
            if isinstance(item.get("shares"), dict):
                extras.shares[row_id] = {
                    str(k): int(v) for k, v in item["shares"].items() if int(v) > 0
                }
            if item.get("unit_price") is not None:
                extras.unit_prices[row_id] = _to_decimal(str(item["unit_price"]))

        expected_raw = snapshot.get("expected", {})
        restored_expected = {
            str(k): float(v) for k, v in expected_raw.items() if isinstance(v, (int, float))
        }
        extras_raw = snapshot.get("extras", {})
        if extras_raw.get("currency") in _SUPPORTED_CURRENCIES:
            extras.currency = str(extras_raw["currency"])
        if extras_raw.get("qty_mode") in {"printed", "unit"}:
            extras.qty_mode = str(extras_raw["qty_mode"])
        if extras_raw.get("tip_mode") in {"percent", "flat"}:
            extras.tip_mode = str(extras_raw["tip_mode"])
        if extras_raw.get("discount_mode") in {"percent", "flat"}:
            extras.discount_mode = str(extras_raw["discount_mode"])
        extras.tip_value = _to_decimal(str(extras_raw.get("tip_value", "0")))
        extras.discount_value = _to_decimal(str(extras_raw.get("discount_value", "0")))
    except (KeyError, TypeError, ValueError) as cause:
        return JSONResponse({"error": f"Invalid snapshot: {cause}"}, status_code=400)

    state.df = restored_rows
    state.expected = restored_expected
    state.tax_included = bool(snapshot.get("tax_included", False))
    _WEB_EXTRAS[session_id] = extras
    return JSONResponse(_state_payload(session_id, state))


async def ai_split_endpoint(request: Request) -> JSONResponse:
    try:
        body = await _json_body(request)
    except ReceiptInputError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    session_id = _session_id_from(body)
    state = _APP_CONTEXT.state_for(session_id)
    extras = _extras_for(session_id)

    raw_items = body.get("items")
    items: list[AssistantItem] = []
    if isinstance(raw_items, list):
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            items.append(
                AssistantItem(
                    item_id=int(entry.get("item_id", len(items))),
                    item=str(entry.get("item", "")),
                    line_total=float(entry.get("line_total", 0.0)),
                    tax_applies=bool(entry.get("tax_applies", True)),
                    shares={
                        str(k): int(v)
                        for k, v in (entry.get("shares") or {}).items()
                        if int(v) > 0
                    },
                )
            )
    else:
        for row in state.df:
            items.append(
                AssistantItem(
                    item_id=row.item_id,
                    item=row.item,
                    line_total=float(row.line_total),
                    tax_applies=row.tax_applies,
                    shares=_row_shares(row, extras),
                )
            )

    raw_people = body.get("people")
    people = (
        [str(p).strip() for p in raw_people if str(p).strip()]
        if isinstance(raw_people, list)
        else []
    )
    tip_raw = body.get("tip")
    discount_raw = body.get("discount")
    tip_mode = (
        str(tip_raw.get("mode", extras.tip_mode))
        if isinstance(tip_raw, dict)
        else extras.tip_mode
    )
    tip_value = (
        float(tip_raw.get("value", extras.tip_value))
        if isinstance(tip_raw, dict)
        else float(extras.tip_value)
    )
    discount_mode = (
        str(discount_raw.get("mode", extras.discount_mode))
        if isinstance(discount_raw, dict)
        else extras.discount_mode
    )
    discount_value = (
        float(discount_raw.get("value", extras.discount_value))
        if isinstance(discount_raw, dict)
        else float(extras.discount_value)
    )

    ai_req = SplitRequest(
        items=items,
        people=people,
        prompt=str(body.get("prompt") or ""),
        strategy=str(body.get("strategy") or ""),
        tip_mode=tip_mode,
        tip_value=tip_value,
        discount_mode=discount_mode,
        discount_value=discount_value,
        tax_included=bool(body.get("tax_included", state.tax_included)),
        paid_by=str(body.get("paid_by") or ""),
        currency=str(body.get("currency") or extras.currency),
    )
    result = run_ai_split(ai_req)
    return JSONResponse({"session_id": session_id, **result})


async def reset_endpoint(request: Request) -> JSONResponse:
    try:
        body = await _json_body(request)
    except ReceiptInputError as cause:
        return JSONResponse({"error": str(cause)}, status_code=400)

    session_id = _session_id_from(body)
    _APP_CONTEXT.sessions.pop(session_id, None)
    _WEB_EXTRAS.pop(session_id, None)
    return JSONResponse(_state_payload(session_id, ReceiptState()))


app = Starlette(
    routes=[
        Route("/", index, methods=["GET"]),
        Route("/api/health", health, methods=["GET"]),
        Route("/api/parse-text", parse_text_endpoint, methods=["POST"]),
        Route("/api/parse-image", parse_image_endpoint, methods=["POST"]),
        Route("/api/correct", correct_endpoint, methods=["POST"]),
        Route("/api/add-row", add_row_endpoint, methods=["POST"]),
        Route("/api/delete-row", delete_row_endpoint, methods=["POST"]),
        Route("/api/assign", assign_endpoint, methods=["POST"]),
        Route("/api/set-shares", set_shares_endpoint, methods=["POST"]),
        Route("/api/bulk-assign", bulk_assign_endpoint, methods=["POST"]),
        Route("/api/rename-person", rename_person_endpoint, methods=["POST"]),
        Route("/api/remove-person", remove_person_endpoint, methods=["POST"]),
        Route("/api/extras", extras_endpoint, methods=["POST"]),
        Route("/api/tax-included", tax_included_endpoint, methods=["POST"]),
        Route("/api/restore", restore_endpoint, methods=["POST"]),
        Route("/api/ai-split", ai_split_endpoint, methods=["POST"]),
        Route("/api/reset", reset_endpoint, methods=["POST"]),
        Mount("/static", app=StaticFiles(directory=str(_STATIC_DIR)), name="static"),
    ]
)


def main() -> None:
    host = os.environ.get("RECEIPT_WEB_HOST", "127.0.0.1")
    port = int(os.environ.get("RECEIPT_WEB_PORT") or os.environ.get("PORT") or "8000")
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
