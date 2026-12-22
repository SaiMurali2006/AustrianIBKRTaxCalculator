"""IBKR Flex XML parser — produces the canonical ParsedData contract."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

import pandas as pd

from models import (
    CASH_BALANCE_COLUMNS,
    CASH_COLUMNS,
    CASH_MOVEMENT_COLUMNS,
    OPEN_POSITION_COLUMNS,
    TRADE_COLUMNS,
    ParsedData,
)


SAMPLE_XML = (Path(__file__).resolve().parent.parent / "sample_flex.xml").read_text(encoding="utf-8")


CORPORATE_ACTION_COLUMNS = [
    "date",
    "datetime",
    "type",
    "symbol",
    "isin",
    "description",
    "quantity",
    "proceeds",
    "currency",
    "splitRatio",
]

_FUND_SUBCATEGORIES = {"ETF", "CEF", "CLOSED-END FUND", "MUTUAL FUND", "FUND"}
_CLOSE_REASONS = {"A": "ASSIGNED", "EX": "EXERCISED", "EP": "EXPIRED"}

_BANK_INCOME_TYPES = {"broker interest received", "deposit interest", "credit interest"}
_BANK_EXPENSE_TYPES = {"broker interest paid", "debit interest"}
_BOND_INCOME_TYPES = {"bond interest received", "bond coupon payment", "bond coupon"}
_BOND_EXPENSE_TYPES = {"bond interest paid"}

_LENDING = re.compile(r"\bsyep\b|stock yield enhancement|securities lending|stock loan", re.I)
_PIL = re.compile(r"payment in lieu|\bpil\b", re.I)
_BANK_INTEREST_TEXT = re.compile(r"credit int|debit int|broker int|deposit int|bank int|interest on cash", re.I)
_WHT_COUNTRY = re.compile(r"-\s*([A-Z]{2})\s+TAX\b")
_CURRENCY_PAIR = re.compile(r"^([A-Z]{3})\.([A-Z]{3})$")
# `proceeds` is the contract value here, not cash that changes hands.
_NOTIONAL_CATEGORIES = {"FUT", "CFD"}
_OCC_OPTION = re.compile(r"^(\S+)\s+\d{6}([CP])(\d{8})$")


def parse(source: str | Path | bytes) -> ParsedData:
    root = _load_xml(source)
    notes: list[dict[str, str]] = []

    trade_attrs = _drop_cancelled(_detail_level(root.findall(".//Trade"), "EXECUTION"), notes)
    cash_attrs = _detail_level(root.findall(".//CashTransaction"), "DETAIL")
    position_attrs = _detail_level(root.findall(".//OpenPosition"), "SUMMARY")

    base = _base_currency(root, trade_attrs + cash_attrs)
    eur_to_base = _eur_to_base(root, base, trade_attrs + cash_attrs)

    fund_isins = {
        a.get("isin", "") for a in trade_attrs + position_attrs + cash_attrs if a.get("isin") and _is_fund(a)
    }
    trades = [_normalise_trade(a, base, eur_to_base) for a in trade_attrs]
    cash = [_normalise_cash(a, base, eur_to_base, fund_isins) for a in cash_attrs]
    corp_actions = [_normalise_corp_action(node.attrib) for node in root.findall(".//CorporateAction")]
    positions = [_normalise_position(a, base, eur_to_base) for a in position_attrs]

    trades_df = pd.DataFrame(trades, columns=TRADE_COLUMNS)
    cash_df = pd.DataFrame(cash, columns=CASH_COLUMNS)

    # Non-securitised derivatives (OPT, FOP) → KZ 857 in the tax engine.
    # Securitised derivatives (WAR, IOPT — warrants, certificates) belong in KZ 995/896
    # which we do not auto-calculate; they join FUND and every unknown category (FUT, BOND, …)
    # in the manual queue so nothing is silently excluded. Currency trades travel as cash movements.
    category = trades_df["assetCategory"]
    conversion = category.eq("CASH") & trades_df["symbol"].str.fullmatch(_CURRENCY_PAIR.pattern)
    stocks = trades_df[category.eq("STK")]
    options = trades_df[category.isin(["OPT", "FOP"])]
    funds = trades_df[~category.isin(["STK", "OPT", "FOP"]) & ~conversion]

    all_cash = cash_df
    prior, cash_df = _split_prior_year(cash_df, _statement_year(trades_df, cash_df))
    bucket = _classify_cash(cash_df)
    _classify_cash(all_cash)
    movements = [
        *(m for a, t in zip(trade_attrs, trades) for m in _trade_movements(a, t)),
        *(_cash_movement(c, c["date"] if i not in prior.index else c["reportDate"])
          for i, c in zip(all_cash.index, all_cash.to_dict("records"))),
        *(_corporate_movement(c) for c in corp_actions if c["proceeds"]),
    ]

    accounts = {a.get("accountId") for a in trade_attrs + cash_attrs if a.get("accountId")}
    if len(accounts) > 1:
        notes.append({
            "severity": "warning", "code": "MULTI_ACCOUNT",
            "title": f"Statement covers {len(accounts)} accounts",
            "detail": "The moving average runs per depot (§27a Abs. 4 Z 3 EStG). Export each account separately.",
        })
    undated = int(trades_df["date"].eq("").sum()) + int(cash_df["date"].eq("").sum())
    if undated:
        notes.append({
            "severity": "critical", "code": "UNDATED_ROWS", "title": f"{undated} row(s) carry no date",
            "detail": "Add the Date/Time field to the Flex Query; without it no exchange rate or tax year can be assigned.",
        })

    return ParsedData(
        stocks=stocks.reset_index(drop=True),
        options=options.reset_index(drop=True),
        funds=funds.reset_index(drop=True),
        dividends=cash_df[bucket.eq("dividends")].reset_index(drop=True),
        bond_interest=cash_df[bucket.eq("bond_interest")].reset_index(drop=True),
        bank_interest=cash_df[bucket.eq("bank_interest")].reset_index(drop=True),
        cash_other=cash_df[bucket.eq("cash_other")].reset_index(drop=True),
        pil_payments=cash_df[bucket.eq("pil_payments")].reset_index(drop=True),
        expenses=cash_df[bucket.eq("expenses")].reset_index(drop=True),
        prior_year_adjustments=prior.reset_index(drop=True),
        all_trades=trades_df.reset_index(drop=True),
        all_cash=cash_df.reset_index(drop=True),
        corporate_actions=pd.DataFrame(corp_actions, columns=CORPORATE_ACTION_COLUMNS),
        open_positions=pd.DataFrame(positions, columns=OPEN_POSITION_COLUMNS),
        cash_movements=pd.DataFrame(
            [m for m in movements if {m["currency"], m["counterCurrency"]} - {"EUR", ""}], columns=CASH_MOVEMENT_COLUMNS,
        ),
        cash_balances=pd.DataFrame(_cash_balances(root), columns=CASH_BALANCE_COLUMNS),
        base_currency=base,
        fund_flag_available=stocks.empty or any("subCategory" in a for a in trade_attrs),
        notes=notes,
    )


# ── cash classification ─────────────────────────────────────────────────────

def _classify_cash(cash: pd.DataFrame) -> pd.Series:
    """Exactly one bucket per row. IBKR's `type` is authoritative; text is consulted only for
    withholding rows (which income do they belong to?) and for exports that left `type` blank."""
    if cash.empty:
        return pd.Series(dtype=str)
    types = cash["type"].str.strip().str.lower()
    texts = cash["description"].str.lower()
    is_wht = types.eq("withholding tax")
    bond_ids = set(cash.loc[types.isin(_BOND_INCOME_TYPES), "isin"]) - {""}
    div_ids = set(cash.loc[types.eq("dividends"), "isin"]) - {""}
    buckets = [
        _bucket(t, d, isin in bond_ids and isin not in div_ids, bool(isin))
        for t, d, isin in zip(types, texts, cash["isin"])
    ]
    result = pd.Series(buckets, index=cash.index)

    expense = types.isin(_BANK_EXPENSE_TYPES) | result.eq("expenses")
    wht = is_wht | (types.eq("") & texts.str.contains("withholding") & cash["amount"].lt(0))
    cash["kind"] = "income"
    cash.loc[expense, "kind"] = "expense"
    cash.loc[wht, "kind"] = "wht"
    return result


def _bucket(type_: str, text: str, is_bond: bool, has_isin: bool) -> str:
    if _PIL.search(text) or "in lieu" in type_:
        return "pil_payments"
    if type_ in _BANK_INCOME_TYPES | _BANK_EXPENSE_TYPES:
        return "pil_payments" if _LENDING.search(text) else "bank_interest"
    if type_ in _BOND_INCOME_TYPES:
        return "bond_interest"
    # Accrued interest paid is acquisition cost of the bond (§27a Abs. 3 Z 2 lit. a EStG),
    # never negative coupon income.
    if type_ in _BOND_EXPENSE_TYPES or "fee" in type_:
        return "expenses"
    if type_ == "dividends":
        return "dividends"
    if type_ == "withholding tax" or (type_ == "" and "withholding" in text):
        if is_bond:
            return "bond_interest"
        if "dividend" in text:
            return "dividends"
        if "bond" in text or "coupon" in text:
            return "bond_interest"
        return "bank_interest" if _BANK_INTEREST_TEXT.search(text) and not has_isin else "dividends"
    if type_:
        return "cash_other"
    if "dividend" in text:
        return "dividends"
    if _BANK_INTEREST_TEXT.search(text):
        return "bank_interest"
    # Unlabelled interest defaults to the 27.5% basket.
    return "bond_interest" if "interest" in text or "coupon" in text else "cash_other"


def _statement_year(trades: pd.DataFrame, cash: pd.DataFrame) -> str:
    """Year IBKR booked the statement in. Only decidable when cash rows carry reportDate."""
    reported = cash["reportDate"].str[:4]
    reported = reported[reported.str.isdigit()]
    if reported.empty:
        return ""
    years = pd.concat([trades["date"].str[:4], reported])
    years = years[years.str.isdigit()]
    return str(years.mode().iloc[0])


def _split_prior_year(cash: pd.DataFrame, year: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """IBKR books dividend/withholding corrections for last year under this year's reportDate but
    with the original payment date. They change last year's return, not this one."""
    if cash.empty or not year:
        return cash.iloc[0:0].copy(), cash.copy()
    mask = cash["reportDate"].str[:4].eq(year) & cash["date"].str[:4].lt(year) & cash["date"].ne("")
    return cash[mask].copy(), cash[~mask].copy()


# ── foreign cash ────────────────────────────────────────────────────────────

def _movement(day: str, stamp: str, currency: str, amount: float, kind: str, **values: object) -> dict[str, object]:
    return {
        "date": day, "datetime": stamp, "currency": currency.upper(), "fxRateToBase": 0.0, "amount": amount,
        "kind": kind, "counterCurrency": "", "counterAmount": 0.0, "payer": "", "symbol": "", **values,
    }


def _trade_movements(attrs: dict[str, str], trade: dict[str, object]) -> list[dict[str, object]]:
    day, stamp, currency = str(trade["date"]), str(trade["datetime"]), str(trade["currency"])
    symbol, category = str(trade["symbol"]), str(trade["assetCategory"])
    quantity, price, proceeds = float(trade["quantity"]), float(trade["tradePrice"]), float(trade["proceeds"])
    if proceeds == 0.0 and category in {"STK", "CASH"}:
        proceeds = -quantity * price
    commission = _num(attrs.get("ibCommission"))
    commission_ccy = attrs.get("ibCommissionCurrency") or currency
    known = {"fxRateToBase": trade["fxRateToBase"], "symbol": symbol}

    rows: list[dict[str, object]] = []
    pair = _CURRENCY_PAIR.match(symbol) if category == "CASH" else None
    if pair:
        legs = sorted([(quantity, pair.group(1)), (proceeds, pair.group(2))])
        (sold, sold_ccy), (bought, bought_ccy) = legs
        rows.append(_movement(day, stamp, sold_ccy, sold, "conversion",
                              fxRateToBase=trade["fxRateToBase"] if sold_ccy == currency else 0.0,
                              counterCurrency=bought_ccy, counterAmount=bought, symbol=symbol))
    else:
        amount = _num(attrs.get("taxes")) + (0.0 if category in _NOTIONAL_CATEGORIES else proceeds)
        if commission_ccy == currency:
            amount, commission = amount + commission, 0.0
        rows.append(_movement(day, stamp, currency, amount, "trade", **known))
    if commission:
        rate = trade["fxRateToBase"] if commission_ccy == currency else 0.0
        rows.append(_movement(day, stamp, commission_ccy, commission, "expense", fxRateToBase=rate, symbol=symbol))
    return rows


def _cash_movement(row: dict[str, object], day: str) -> dict[str, object]:
    """Corrections dated last year moved the cash when they were booked, hence the separate `day`."""
    type_ = str(row["type"]).lower()
    kind = "transfer" if "deposit" in type_ and "withdraw" in type_ else "expense" if row["kind"] == "expense" else "income"
    stamp = str(row["datetime"]) if day == row["date"] else day
    return _movement(day, stamp, str(row["currency"]), float(row["amount"]), kind, fxRateToBase=row["fxRateToBase"],
                     payer=str(row["isin"] or row["symbol"]), symbol=str(row["symbol"]))


def _corporate_movement(action: dict[str, object]) -> dict[str, object]:
    return _movement(str(action["date"]), str(action["datetime"]), str(action["currency"]), float(action["proceeds"]),
                     "trade", symbol=str(action["symbol"]))


def _cash_balances(root: ET.Element) -> list[dict[str, object]]:
    """Opening and closing cash per currency. A daily breakdown repeats each currency: the first
    row opens the period, the last one closes it."""
    totals: dict[tuple[str, str], dict[str, object]] = {}
    for node in root.findall(".//CashReportCurrency"):
        currency = node.get("currency", "").upper()
        if not re.fullmatch(r"[A-Z]{3}", currency) or node.get("startingCash") is None or node.get("endingCash") is None:
            continue
        day = _norm_datetime(node.get("fromDate", ""))[0]
        row = totals.setdefault((node.get("accountId", ""), currency), {
            "currency": currency, "starting": _num(node.get("startingCash")), "ending": 0.0, "fromDate": day,
        })
        row["ending"] = _num(node.get("endingCash"))
    if not totals:
        return []
    summed = pd.DataFrame(list(totals.values())).groupby("currency", as_index=False)
    return summed.agg({"starting": "sum", "ending": "sum", "fromDate": "min"}).to_dict("records")


# ── node selection ──────────────────────────────────────────────────────────

def _detail_level(nodes: list[ET.Element], preferred: str) -> list[dict[str, str]]:
    """A Flex Query can export the same booking at several levels of detail. Keep one level."""
    attrs = [dict(n.attrib) for n in nodes]
    levels = {a.get("levelOfDetail", "").upper() for a in attrs} - {""}
    if len(levels) <= 1:
        return attrs
    keep = preferred if preferred in levels else sorted(levels)[0]
    return [a for a in attrs if a.get("levelOfDetail", "").upper() in {keep, ""}]


def _drop_cancelled(trades: list[dict[str, str]], notes: list[dict[str, str]]) -> list[dict[str, str]]:
    """Remove cancellations together with the trade they cancel."""
    def cancelled(a: dict[str, str]) -> bool:
        return "(CA" in a.get("buySell", "").upper() or a.get("transactionType", "").lower() == "tradecancel"

    result = [a for a in trades if not cancelled(a)]
    unmatched = 0
    for c in (a for a in trades if cancelled(a)):
        match = next(
            (
                i for i, a in enumerate(result)
                if a.get("symbol") == c.get("symbol")
                and _num(a.get("tradePrice")) == _num(c.get("tradePrice"))
                and abs(_num(a.get("quantity")) + _num(c.get("quantity"))) < 1e-9
            ),
            None,
        )
        if match is None:
            unmatched += 1
        else:
            result.pop(match)
    if unmatched:
        notes.append({
            "severity": "critical", "code": "CANCELLED_TRADE",
            "title": f"{unmatched} trade cancellation(s) without a matching trade",
            "detail": "The cancelled trade is probably in another statement. Check the affected positions by hand.",
        })
    return result


# ── currency base ───────────────────────────────────────────────────────────

def _base_currency(root: ET.Element, rows: list[dict[str, str]]) -> str:
    """fxRateToBase converts to the ACCOUNT currency, which need not be EUR."""
    info = root.find(".//AccountInformation")
    if info is not None and info.get("currency"):
        return str(info.get("currency")).upper()
    unit = {a.get("currency", "EUR").upper() for a in rows if _num(a.get("fxRateToBase")) == 1.0}
    foreign = sorted(unit - {"EUR"})
    return foreign[0] if foreign and "EUR" not in unit else "EUR"


def _eur_to_base(root: ET.Element, base: str, rows: list[dict[str, str]]) -> dict[str, float]:
    if base == "EUR":
        return {}
    rates: dict[str, float] = {}
    for a in rows:
        if a.get("currency", "").upper() == "EUR" and _num(a.get("fxRateToBase")) > 0:
            rates[_when(a)[0]] = _num(a.get("fxRateToBase"))
    for node in root.findall(".//ConversionRate"):
        if node.get("fromCurrency") == "EUR" and node.get("toCurrency") == base and _num(node.get("rate")) > 0:
            rates[_norm_datetime(node.get("reportDate", ""))[0]] = _num(node.get("rate"))
    return rates


def _fx_to_eur(attrs: dict[str, str], day: str, base: str, eur_to_base: dict[str, float]) -> float:
    """0.0 means "no usable broker rate" — the engine then relies on the ECB or flags the row."""
    rate = _num(attrs.get("fxRateToBase"))
    if base == "EUR":
        return rate
    eur = eur_to_base.get(day, 0.0)
    return rate / eur if eur > 0 else 0.0


# ── row normalisation ───────────────────────────────────────────────────────

def _load_xml(source: str | Path | bytes) -> ET.Element:
    if isinstance(source, bytes):
        return ET.fromstring(source)
    if isinstance(source, str) and source.lstrip().startswith("<"):
        return ET.fromstring(source.encode("utf-8"))
    return ET.parse(Path(source)).getroot()


def _norm_datetime(raw: str) -> tuple[str, str]:
    """→ ("YYYYMMDD", "YYYYMMDD;HHMMSS"). Ambiguous formats are refused: reading 03/04 the wrong
    way round would silently pick the wrong rate, or the wrong year."""
    text = (raw or "").strip()
    if not text:
        return "", ""
    m = re.match(r"^(\d{4})-?(\d{2})-?(\d{2})(?:[;,\sT]+(\d{2}):?(\d{2}):?(\d{2})?)?", text)
    if m:
        day = "".join(m.group(1, 2, 3))
        datetime.strptime(day, "%Y%m%d")
        clock = "".join(g or "00" for g in m.group(4, 5, 6)) if m.group(4) else ""
        return day, f"{day};{clock}" if clock else day
    m = re.match(r"^(\d{1,2}-[A-Za-z]{3}-\d{2,4})", text)
    if m:
        fmt = "%d-%b-%Y" if len(m.group(1).rsplit("-", 1)[1]) == 4 else "%d-%b-%y"
        day = datetime.strptime(m.group(1), fmt).strftime("%Y%m%d")
        return day, day
    raise ValueError(f"unsupported date format {text!r} — set the Flex Query date format to yyyyMMdd")


def _when(attrs: dict[str, str], *fallbacks: str) -> tuple[str, str]:
    for key in ("dateTime", *fallbacks, "tradeDate", "settleDate", "reportDate"):
        if attrs.get(key):
            return _norm_datetime(attrs[key])
    return "", ""


def _is_fund(attrs: dict[str, str]) -> bool:
    return (
        attrs.get("subCategory", "").strip().upper() in _FUND_SUBCATEGORIES
        or attrs.get("assetCategory", "").upper() == "FUND"
    )


def _normalise_trade(attrs: dict[str, str], base: str, eur_to_base: dict[str, float]) -> dict[str, object]:
    day, stamp = _when(attrs)
    symbol = attrs.get("symbol", "")
    occ = _OCC_OPTION.match(symbol)
    codes = {c.strip().upper() for c in re.split(r"[;,]", attrs.get("notes", ""))}
    currency = attrs.get("currency", "EUR")
    commission = _num(attrs.get("ibCommission"))
    commission_ccy = attrs.get("ibCommissionCurrency") or currency
    fx_base = _num(attrs.get("fxRateToBase"))
    if commission_ccy != currency and commission_ccy == base and fx_base > 0:
        commission /= fx_base
    return {
        "date": day,
        "datetime": stamp,
        "currency": currency,
        "fxRateToBase": _fx_to_eur(attrs, day, base, eur_to_base),
        "assetCategory": attrs.get("assetCategory", "").upper(),
        "symbol": symbol,
        "description": attrs.get("description", ""),
        "isin": attrs.get("isin", ""),
        "quantity": _num(attrs.get("quantity")),
        "tradePrice": _num(attrs.get("tradePrice")),
        "proceeds": _num(attrs.get("proceeds")),
        "ibCommission": commission,
        "openCloseIndicator": attrs.get("openCloseIndicator", ""),
        "cost": _num(attrs.get("cost")),
        "fifoPnlRealized": _num(attrs.get("fifoPnlRealized")),
        "buySell": attrs.get("buySell", "").upper(),
        "settleDate": _norm_datetime(attrs.get("settleDateTarget", ""))[0],
        "isFund": _is_fund(attrs),
        "closeReason": next((v for k, v in _CLOSE_REASONS.items() if k in codes), ""),
        "underlying": attrs.get("underlyingSymbol") or (occ.group(1) if occ else ""),
        "putCall": (attrs.get("putCall") or (occ.group(2) if occ else ""))[:1].upper(),
        "strike": _num(attrs.get("strike")) or (int(occ.group(3)) / 1000 if occ else 0.0),
    }


def _normalise_cash(
    attrs: dict[str, str], base: str, eur_to_base: dict[str, float], fund_isins: set[str],
) -> dict[str, object]:
    day, stamp = _when(attrs, "settleDate")
    text = attrs.get("description", "") or ""
    country = _WHT_COUNTRY.search(text)
    source = country.group(1) if country else ""
    # IBKR Ireland is the only IBKR entity that withholds on credit interest, always at 20%.
    if not source and "20%" in text and _BANK_INTEREST_TEXT.search(text):
        source = "IE"
    return {
        "date": day,
        "datetime": stamp,
        "currency": attrs.get("currency", "EUR"),
        "fxRateToBase": _fx_to_eur(attrs, day, base, eur_to_base),
        "symbol": attrs.get("symbol", ""),
        "description": text,
        "isin": attrs.get("isin", ""),
        "amount": _num(attrs.get("amount")),
        "type": attrs.get("type", "") or "",
        "tax": _num(attrs.get("tax")),
        "kind": "",
        "sourceCountry": source,
        "isFund": _is_fund(attrs) or attrs.get("isin", "") in fund_isins,
        "reportDate": _norm_datetime(attrs.get("reportDate", ""))[0],
    }


def _normalise_corp_action(attrs: dict[str, str]) -> dict[str, object]:
    day, stamp = _when(attrs, "reportDate")
    text = attrs.get("description", attrs.get("actionDescription", ""))
    return {
        "date": day,
        "datetime": stamp,
        "type": attrs.get("type", ""),
        "symbol": attrs.get("symbol", ""),
        "isin": attrs.get("isin", ""),
        "description": text,
        "quantity": _num(attrs.get("quantity")),
        "proceeds": _num(attrs.get("proceeds")),
        "currency": attrs.get("currency", "EUR"),
        "splitRatio": _split_ratio(text),
    }


def _split_ratio(text: str) -> float:
    """New shares per old share, or 0.0 when the text describes no split."""
    if "split" not in text.lower():
        return 0.0
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:for|:)\s*(\d+(?:\.\d+)?)", text, re.I)
    if not m or float(m.group(2)) == 0.0:
        return 0.0
    return float(m.group(1)) / float(m.group(2))


def _normalise_position(attrs: dict[str, str], base: str, eur_to_base: dict[str, float]) -> dict[str, object]:
    day = _norm_datetime(attrs.get("reportDate", ""))[0]
    return {
        "symbol": attrs.get("symbol", ""),
        "isin": attrs.get("isin", ""),
        "assetCategory": attrs.get("assetCategory", "").upper(),
        "quantity": _num(attrs.get("position") or attrs.get("quantity")),
        "markPrice": _num(attrs.get("markPrice")),
        "currency": attrs.get("currency", "EUR"),
        "fxRateToBase": _fx_to_eur(attrs, day, base, eur_to_base),
        "date": day,
    }


def _num(value: str | None) -> float:
    if value in (None, ""):
        return 0.0
    try:
        return float(value)
    except ValueError:
        return 0.0
