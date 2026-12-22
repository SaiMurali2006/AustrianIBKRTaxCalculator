"""FastAPI surface for the Austrian KeSt engine.

Run from the repo root so the engine's absolute imports (`from models import …`)
resolve:  uvicorn backend.main:app --reload

This layer only parses → serializes. All tax/E1kv logic stays in tax_engine.py. Two-step
cache: parse keyed by content hash, calc keyed additionally by every option, so a toggle
never re-parses.
"""

from __future__ import annotations

import hashlib
import io
from collections import OrderedDict
from typing import Any

import pandas as pd
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from currency_provider import ECBRateProvider
from models import FundReport, OpeningPosition, ParsedData, SplitAdjustment, TaxProfile, TaxResult
from parsers import BROKER_REGISTRY, BROKER_SAMPLES, get_parser
from tax_engine import E1KV_FORM, TaxAggregator, simulate_e1kv, years_in_parsed
from tax_tables import TARIFF

from .serialize import parsed_summary, plan_to_json, result_to_json

app = FastAPI(title="Austrian KeSt Engine API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

_CACHE_LIMIT = 64
_PARSED: OrderedDict[str, ParsedData] = OrderedDict()
_RESULTS: OrderedDict[str, TaxResult] = OrderedDict()

_MULTI_YEAR_MSG = (
    "Statement spans multiple tax years: {years}. Austrian §27a EStG forbids cross-year "
    "loss offsets for private investors — each year must be filed independently. Export one "
    "IBKR Flex Query per year (set the period to a single calendar year) and re-upload."
)


def _remember(cache: OrderedDict[str, Any], key: str, value: Any) -> None:
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > _CACHE_LIMIT:
        cache.popitem(last=False)


def _parse_payload(broker: str, payload: bytes | str, label: str) -> tuple[str, ParsedData, list[int]]:
    raw = payload if isinstance(payload, bytes) else payload.encode()
    parse_key = "parse_" + hashlib.md5(raw).hexdigest() + broker
    if parse_key not in _PARSED:
        try:
            parsed = get_parser(broker)(payload)
        except Exception as exc:  # boundary validation only — never leak a stack trace
            raise HTTPException(422, f"Could not parse {label}: {exc}") from exc
        _remember(_PARSED, parse_key, parsed)
    _PARSED.move_to_end(parse_key)
    parsed = _PARSED[parse_key]
    years = years_in_parsed(parsed)
    if len(years) > 1:
        raise HTTPException(422, f"{label}: " + _MULTI_YEAR_MSG.format(years=", ".join(map(str, years))))
    return parse_key, parsed, years


@app.get("/api/brokers")
def brokers() -> list[dict[str, Any]]:
    return [{"name": name, "hasSample": name in BROKER_SAMPLES} for name in BROKER_REGISTRY]


@app.post("/api/parse")
async def parse(
    broker: str = Form(...),
    use_sample: bool = Form(False),
    file: UploadFile | None = File(None),
    history: list[UploadFile] = File(default=[]),
) -> dict[str, Any]:
    if broker not in BROKER_REGISTRY:
        raise HTTPException(400, f"Unknown broker: {broker!r}")

    if file is not None:
        payload: bytes | str = await file.read()
    elif use_sample and broker in BROKER_SAMPLES:
        payload = BROKER_SAMPLES[broker]
    else:
        raise HTTPException(400, "Provide a statement file or enable the embedded sample.")

    parse_key, parsed, years = _parse_payload(broker, payload, "the statement")

    earlier: list[dict[str, Any]] = []
    past_statements: list[ParsedData] = []
    for upload in history:
        name = upload.filename or "earlier statement"
        key, past_parsed, past = _parse_payload(broker, await upload.read(), name)
        if not past:
            raise HTTPException(422, f"{name} contains no dated rows.")
        if years and past[0] >= years[0]:
            raise HTTPException(422, f"{name} covers {past[0]}. Earlier statements must end before {years[0]}.")
        if past[0] in {e["year"] for e in earlier}:
            raise HTTPException(422, f"Two earlier statements cover {past[0]}. Purchases would count twice.")
        earlier.append({"key": key, "name": name, "year": past[0]})
        past_statements.append(past_parsed)

    return {
        "parseKey": parse_key,
        "years": years,
        "history": sorted(earlier, key=lambda e: e["year"]),
        **parsed_summary(parsed, past_statements),
    }


class ProfileIn(BaseModel):
    otherIncome: float | None = Field(None, ge=0)
    employee: bool = True
    otherNonwage: float = Field(0.0, ge=0)

    def to_model(self) -> TaxProfile:
        return TaxProfile(self.otherIncome, self.employee, self.otherNonwage)


class OpeningIn(BaseModel):
    quantity: float = Field(ge=0)
    avgCostEur: float = Field(ge=0)


class SplitIn(BaseModel):
    isin: str
    date: str
    ratio: float = Field(gt=0)


class FundReportIn(BaseModel):
    isin: str
    date: str = Field("", pattern=r"^(\d{8})?$")
    deemedIncomePs: float = 0.0
    distributionPs: float = Field(0.0, ge=0)
    creditableWhtPs: float = Field(0.0, ge=0)
    basisCorrectionPs: float = 0.0
    nonReporting: bool = False
    firstPrice: float = Field(0.0, ge=0)
    lastPrice: float = Field(0.0, ge=0)
    currency: str = Field("EUR", pattern=r"^[A-Z]{3}$")

    def to_model(self) -> FundReport:
        return FundReport(
            self.isin, self.date, self.deemedIncomePs, self.distributionPs, self.creditableWhtPs,
            self.basisCorrectionPs, self.nonReporting, self.firstPrice, self.lastPrice, self.currency,
        )


class CalcRequest(BaseModel):
    parseKey: str
    historyKeys: list[str] = []
    includeFees: bool = False
    lendingToTariff: bool = False
    excludedIsins: list[str] = []
    altbestandQuantities: dict[str, float] = {}
    openingPositions: dict[str, OpeningIn] = {}
    splits: list[SplitIn] = []
    fundReports: list[FundReportIn] = []
    profile: ProfileIn = ProfileIn()


class PlannedSale(BaseModel):
    symbol: str
    isin: str = ""
    quantity: float = Field(gt=0)
    priceEur: float = Field(ge=0)


class PlanRequest(CalcRequest):
    sales: list[PlannedSale] = []


class SimulateRequest(BaseModel):
    fields: dict[str, float]
    year: int
    profile: ProfileIn = ProfileIn()
    creditIncome: float | None = Field(None, ge=0)


def _parsed(key: str) -> ParsedData:
    parsed = _PARSED.get(key)
    if parsed is None:
        raise HTTPException(404, "Unknown parseKey — re-upload the statement.")
    return parsed


def _run(req: CalcRequest, sales: list[PlannedSale] | None = None) -> TaxResult:
    return TaxAggregator(
        ECBRateProvider(),
        include_fees=req.includeFees,
        profile=req.profile.to_model(),
        lending_to_tariff=req.lendingToTariff,
    ).run(
        _parsed(req.parseKey),
        excluded_isins=set(req.excludedIsins),
        altbestand_quantities=req.altbestandQuantities or None,
        history=[_parsed(key) for key in req.historyKeys],
        opening_positions={k: OpeningPosition(v.quantity, v.avgCostEur) for k, v in req.openingPositions.items()},
        fund_reports=[r.to_model() for r in req.fundReports],
        splits=[SplitAdjustment(s.isin, s.date, s.ratio) for s in req.splits],
        hypothetical_sales=[
            {"symbol": s.symbol, "isin": s.isin, "quantity": s.quantity, "price_eur": s.priceEur} for s in sales or []
        ],
    )


def _calculate(req: CalcRequest) -> tuple[str, TaxResult]:
    options = req.model_dump_json(include=set(CalcRequest.model_fields))
    calc_key = "calc_" + hashlib.md5(options.encode()).hexdigest()
    if calc_key not in _RESULTS:
        _remember(_RESULTS, calc_key, _run(req))
    _RESULTS.move_to_end(calc_key)
    return calc_key, _RESULTS[calc_key]


@app.post("/api/calculate")
def calculate(req: CalcRequest) -> dict[str, Any]:
    calc_key, result = _calculate(req)
    return {"calcKey": calc_key, **result_to_json(result)}


@app.post("/api/plan")
def plan(req: PlanRequest) -> dict[str, Any]:
    """Re-runs the engine with the planned sales added as trades on 31 December."""
    _, before = _calculate(req)
    after = _run(req, req.sales) if req.sales else before
    return {"before": plan_to_json(before), "after": plan_to_json(after)}


@app.get("/api/e1kv-form")
def e1kv_form() -> dict[str, Any]:
    return {"sections": E1KV_FORM, "years": sorted(TARIFF)}


@app.post("/api/simulate")
def simulate(req: SimulateRequest) -> dict[str, Any]:
    try:
        return simulate_e1kv(req.fields, req.profile.to_model(), req.year, req.creditIncome)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _csv_stream(df: pd.DataFrame, filename: str) -> StreamingResponse:
    buf = io.StringIO()
    df.to_csv(buf, index=False)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/export/{kind}")
def export(kind: str, calcKey: str) -> StreamingResponse:
    result = _RESULTS.get(calcKey)
    if result is None:
        raise HTTPException(404, "Unknown calcKey — recalculate first.")
    year = str(result.tax_year) if result.tax_year else "unknown"

    if kind == "e1kv":
        df = pd.DataFrame(
            [{"E1kv_Field": f, "Amount_EUR": a} for f, a in sorted(result.e1kv_fields.items())]
        )
        return _csv_stream(df, f"E1kv_Report_{year}.csv")
    if kind == "audit":
        return _csv_stream(result.audit, "transaction_audit.csv")
    if kind == "manual":
        return _csv_stream(result.manual_processing, "manual_processing_required.csv")
    raise HTTPException(404, f"Unknown export kind: {kind!r}")
