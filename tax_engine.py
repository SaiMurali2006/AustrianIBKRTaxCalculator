"""Austrian KESt engine — broker-agnostic, operates on ParsedData.

E1kv Kennzahl mapping (foreign broker, e.g. IBKR) — verified against BMF E1kv 2025
(version 27.06.2025):
  994  ausländische Substanzgewinne — stocks/ETFs/bonds (§27 Abs. 3, 27.5%)
  892  realized capital losses, stocks/ETFs/bonds (§27 Abs. 3, 27.5%)
  857  Einkünfte aus nicht verbrieften Derivaten ohne freiwilligem Steuerabzug
       (§27a Abs. 2) — options/FOP net, taxed at the GENERAL TARIFF (not 27.5%)
  863  foreign dividends AND bond coupon interest (§27 Abs. 2, 27.5%)
  898  fund distributions, 937 deemed fund distributions (§186 InvFG, 27.5%)
  861  foreign bank deposit interest (§27a Abs. 1 Z 1, 25%)
  998  creditable foreign withholding tax (27.5% basket)
  901  creditable foreign withholding tax (25% basket)

Three pots, never netted against each other (§27 Abs. 8 Z 1 and Z 3 EStG):
  27.5% pot — stocks, funds, dividends, bond interest
  25%   pot — bank deposit interest
  tariff    — non-securitised derivatives, priced at the person's marginal tariff
No pot carries a loss into another year.
"""

from __future__ import annotations

import copy
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd

from currency_provider import ECBRateProvider
from models import (
    FundReport,
    OpeningPosition,
    ParsedData,
    SplitAdjustment,
    TaxProfile,
    TaxResult,
)
from tax_tables import (
    DEFAULT_TREATY_CAP,
    FREIGRENZE_CAPITAL,
    TARIFF,
    VERANLAGUNGSFREIBETRAG,
    income_tax,
    marginal_rate,
    tariff_year,
    treaty_cap,
)


KEST_RATE = 0.275
KEST_RATE_BANK = 0.25
DBA_DIVIDEND_CAP = DEFAULT_TREATY_CAP

EXEMPT = "PRE-2011 EXEMPT"
NOT_DEDUCTIBLE = "NOT DEDUCTIBLE"
REPLACED = "SEE OEKB REPORT"
LENDING_WHT = "940 (MANUAL)"
_NO_TAX_FIELDS = {"", EXEMPT, NOT_DEDUCTIBLE, REPLACED, LENDING_WHT}
_EPS = 1e-6


# ── shared ledger ───────────────────────────────────────────────────────────

@dataclass
class _Source:
    """Income of one payer with the tax withheld on it. cap=None: amount already creditable (OeKB)."""

    gross: float = 0.0
    wht: float = 0.0
    cap: float | None = DEFAULT_TREATY_CAP

    def creditable(self) -> float:
        paid = max(0.0, self.wht)   # a net refund is not a tax paid
        return paid if self.cap is None else min(paid, max(0.0, self.gross) * self.cap)


@dataclass
class _Ledger:
    stock_gain: float = 0.0
    stock_loss: float = 0.0
    deriv_gain: float = 0.0
    deriv_loss: float = 0.0
    sources: dict[tuple[str, str], _Source] = field(default_factory=dict)
    bank: _Source = field(default_factory=_Source)

    def apply(self, row: dict[str, object]) -> bool:
        """Post one audit row. Returns False for rows without tax effect."""
        kz = str(row.get("e1kv_field", ""))
        if kz in _NO_TAX_FIELDS:
            return False
        pnl = float(row.get("realized_pnl_eur") or 0.0)
        if kz in {"998", "901"}:
            source = self._source(row) if kz == "998" else self.bank
            source.wht -= float(row.get("price_eur") or 0.0)
            cap = row.get("treaty_cap")
            source.cap = None if cap is None or pd.isna(cap) else float(cap)
        elif kz == "861":
            self.bank.gross += pnl
        elif kz == "857":
            self.deriv_gain += max(0.0, pnl)
            self.deriv_loss += min(0.0, pnl)
        elif kz in {"994", "892"}:
            self.stock_gain += max(0.0, pnl)
            self.stock_loss += min(0.0, pnl)
        else:
            self._source(row).gross += pnl
        return True

    def _source(self, row: dict[str, object]) -> _Source:
        payer = str(row.get("isin") or row.get("symbol") or "")
        return self.sources.setdefault((str(row.get("category", "")), payer), _Source())

    def gross(self, category: str) -> float:
        return sum(s.gross for (cat, _), s in self.sources.items() if cat == category)

    @property
    def tariff(self) -> float:
        return self.deriv_gain + self.deriv_loss


def _compute_tax(ledger: _Ledger) -> dict[str, float]:
    """Ledger → tax. Single source of the §27a math shared by the final calculation, the running
    pot and the planner, so they can never diverge.

    Losses are set against income without a withholding-tax credit first and only then against
    credit-bearing income, lowest credit rate first (E1kv note 19: preserve the credit as far as
    possible). Whatever credit-bearing income is consumed loses its credit proportionally
    (E1kv note 22)."""
    basket_27 = ledger.stock_gain + ledger.stock_loss + sum(s.gross for s in ledger.sources.values())
    basket_25 = ledger.bank.gross
    taxable_27 = max(0.0, basket_27)
    taxable_25 = max(0.0, basket_25)

    bearing = [(s.gross, s.creditable()) for s in ledger.sources.values() if s.gross > 0 and s.creditable() > 0]
    capped_27 = sum(c for _, c in bearing)
    unallocated = max(0.0, sum(g for g, _ in bearing) - taxable_27)
    creditable_27 = 0.0
    for gross, credit in sorted(bearing, key=lambda s: s[1] / s[0]):
        used = min(unallocated, gross)
        unallocated -= used
        creditable_27 += credit * (1.0 - used / gross)
    creditable_25 = ledger.bank.creditable()

    paid = max(0.0, ledger.bank.wht) + sum(max(0.0, s.wht) for s in ledger.sources.values())
    gross_27 = taxable_27 * KEST_RATE
    gross_25 = taxable_25 * KEST_RATE_BANK
    net_27 = max(0.0, gross_27 - creditable_27)
    net_25 = max(0.0, gross_25 - creditable_25)

    below = 0.0 < taxable_27 + taxable_25 + max(0.0, ledger.tariff) <= FREIGRENZE_CAPITAL
    if below:
        net_27 = net_25 = 0.0
    return {
        "basket_27": basket_27,
        "basket_25": basket_25,
        "taxable_27": taxable_27,
        "taxable_25": taxable_25,
        "creditable_27": creditable_27,
        "creditable_25": creditable_25,
        "gross_27": gross_27,
        "gross_25": gross_25,
        "net_27": net_27,
        "net_25": net_25,
        "above_cap": max(0.0, paid - capped_27 - creditable_25),
        "lost_to_offset": capped_27 - creditable_27,
        "below_threshold": float(below),
    }


# ── tariff ──────────────────────────────────────────────────────────────────

def _assessed_income(profile: TaxProfile, nonwage: float) -> float:
    """Taxable income after the §39 Abs. 5 Veranlagungsfreibetrag, which only wage earners get and
    which tapers to zero between 730 and 1,460 EUR of non-wage income."""
    allowance = 0.0
    if profile.employee and nonwage > 0:
        allowance = max(0.0, VERANLAGUNGSFREIBETRAG - max(0.0, nonwage - VERANLAGUNGSFREIBETRAG))
    return max(0.0, float(profile.other_income or 0.0) + nonwage - min(allowance, max(0.0, nonwage)))


def _tariff_tax(profile: TaxProfile, amount: float, year: int | None) -> float:
    """Extra income tax caused by adding tariff capital income on top of everything else.
    A net loss saves nothing: §27 Abs. 8 Z 4 bars offsetting it against other income."""
    before = income_tax(_assessed_income(profile, profile.other_nonwage), year)
    after = income_tax(_assessed_income(profile, profile.other_nonwage + max(0.0, amount)), year)
    return after - before


def _regular_option(
    profile: TaxProfile,
    tariff_amount: float,
    special_income: float,
    credits: float,
    special_tax: float,
    year: int | None,
) -> dict[str, float | bool]:
    """§27a Abs. 5 Regelbesteuerungsoption: all special-rate income at the tariff instead.
    The treaty credit is limited to the average Austrian tax on that income."""
    base = _assessed_income(profile, profile.other_nonwage + max(0.0, tariff_amount))
    total_tax = income_tax(base + special_income, year)
    extra = total_tax - income_tax(base, year)
    average = total_tax / (base + special_income) if base + special_income > 0 else 0.0
    credit = min(credits, average * special_income, extra)
    option_tax = extra - credit
    return {
        "special_tax": _cents(special_tax),
        "regular_tax": _cents(option_tax),
        "saving": _cents(special_tax - option_tax),
        "recommended": option_tax < special_tax - 0.005,
        "marginal_rate": marginal_rate(base + special_income, year),
    }


# ── processors ──────────────────────────────────────────────────────────────

@dataclass
class _Position:
    symbol: str
    isin: str
    qty: float = 0.0
    avg_cost: float = 0.0
    alt_qty: float = 0.0
    short_qty: float = 0.0
    short_avg: float = 0.0
    is_fund: bool = False


class CapitalGainsProcessor:
    """Moving-average stock processor following Austrian average cost logic.

    The average runs per ISIN (§27a Abs. 4 Z 3 EStG), not per ticker. Altbestand handling
    (§124b Z 185 EStG): a marked ISIN can carry a frozen tax-exempt pool. SELLs deplete the
    Altbestand pool first; the remaining quantity hits the taxable Neubestand pool which carries
    the moving-average cost basis.
    """

    def __init__(
        self,
        fx_provider: ECBRateProvider,
        include_fees: bool = False,
        excluded_isins: set[str] | None = None,
        altbestand_quantities: dict[str, float] | None = None,
        opening_positions: dict[str, OpeningPosition] | None = None,
        premiums: dict[int, float] | None = None,
        fund_reports: Iterable[FundReport] = (),
        splits: Iterable[SplitAdjustment] = (),
        tax_year: int | None = None,
    ) -> None:
        self.fx_provider = fx_provider
        self.include_fees = include_fees
        self.excluded_isins = {i.strip() for i in (excluded_isins or set()) if i}
        self.altbestand_quantities = {
            (k or "").strip(): max(0.0, float(v))
            for k, v in (altbestand_quantities or {}).items()
            if (k or "").strip()
        }
        self.opening_positions = opening_positions or {}
        self.premiums = premiums or {}
        self.fund_reports = list(fund_reports)
        self.splits = list(splits)
        self.tax_year = tax_year
        self.positions: dict[str, _Position] = {}
        self.missing: list[dict[str, object]] = []
        self.short_sales = 0
        self._isin_of: dict[str, str] = {}

    def process(self, trades: pd.DataFrame) -> tuple[float, float, pd.DataFrame]:
        rows: list[dict[str, object]] = []
        records = [] if trades.empty else trades.to_dict("records")
        for trade in records:
            if trade.get("isin"):
                self._isin_of[str(trade["symbol"])] = str(trade["isin"])
        for key in self.opening_positions:
            self._position(self._isin_of.get(key, key), key)

        stream: list[tuple[str, int, int, str, object]] = []
        for i, trade in enumerate(records):
            stream.append((str(trade["datetime"] or trade["date"]), 1, i, "trade", trade))
        for i, split in enumerate(self.splits):
            stream.append((split.date, 0, i, "split", split))
        for i, report in enumerate(self.fund_reports):
            day = f"{(report.date or str(self.tax_year))[:4]}1231" if report.non_reporting else report.date
            stream.append((f"{day};235959", 2, i, "fund", report))

        for stamp, _, _, kind, item in sorted(stream, key=lambda s: s[:3]):
            if kind == "trade":
                row = self._trade(item)
                if not item.get("_history"):
                    rows.append(row)
            elif kind == "split":
                self._split(item)
            else:
                booked = self._fund(item, stamp[:8])
                if self.tax_year is None or stamp[:4] == str(self.tax_year):
                    rows.extend(booked)

        pnl = [float(r["realized_pnl_eur"]) for r in rows if r["category"] == "STK"]
        return sum(p for p in pnl if p > 0), sum(p for p in pnl if p < 0), pd.DataFrame(rows)

    def _position(self, isin: str, symbol: str) -> _Position:
        key = isin or symbol
        if key not in self.positions:
            alt = 0.0
            if isin in self.excluded_isins:
                # Marked without a quantity → treat the whole ISIN as Altbestand.
                # Marked WITH a quantity → only that quantity is exempt.
                alt = self.altbestand_quantities.get(isin, float("inf"))
            position = _Position(symbol=symbol, isin=isin, alt_qty=alt)
            opening = self.opening_positions.get(isin) or self.opening_positions.get(symbol)
            if opening is not None:
                position.qty = max(0.0, float(opening.quantity))
                position.avg_cost = max(0.0, float(opening.avg_cost_eur))
            self.positions[key] = position
        return self.positions[key]

    def _trade(self, trade: dict[str, object]) -> dict[str, object]:
        qty = abs(float(trade["quantity"]))
        price = float(trade["tradePrice"])
        currency = str(trade["currency"])
        rate, fx = self.fx_provider.convert(1.0, currency, str(trade["date"]), trade.get("fxRateToBase"))
        price_eur = price * rate
        commission_eur = abs(float(trade["ibCommission"])) * rate
        fee = commission_eur if self.include_fees else 0.0
        symbol = str(trade["symbol"])
        isin = str(trade.get("isin") or "") or self._isin_of.get(symbol, "")
        position = self._position(isin, symbol)
        position.symbol = symbol
        position.is_fund = position.is_fund or bool(trade.get("isFund"))
        action = _trade_action(trade, float(trade["quantity"]))
        # Option premium settled through this delivery: positive = received (EStR Rz 6176).
        premium = self.premiums.get(int(trade.get("_row", -1)), 0.0)
        opening_leg = "O" in str(trade.get("openCloseIndicator") or "").upper()

        old_qty, old_avg = position.qty, position.avg_cost
        realized = 0.0
        alt_used = 0.0
        source = ""

        if action == "BUY":
            cover = min(qty, position.short_qty)
            if cover > 0:
                share = cover / qty
                realized = cover * (position.short_avg - price_eur) + (premium - fee) * share
                position.short_qty -= cover
                source = "short sale"
            added = qty - cover
            if added > 0:
                # Post-2011 BUYs always feed the Neubestand pool — they are NOT Altbestand.
                cost = position.qty * position.avg_cost + added * price_eur + (fee - premium) * added / qty
                position.qty += added
                position.avg_cost = cost / position.qty
        elif qty > 0:
            if isin in self.excluded_isins:
                alt_used = min(qty, position.alt_qty)
                position.alt_qty = max(0.0, position.alt_qty - alt_used)
            taxable = qty - alt_used
            known = min(taxable, position.qty)
            excess = taxable - known if taxable - known > _EPS else 0.0
            net_per_unit = price_eur + (premium - fee) / qty
            if known > 0:
                realized += known * (net_per_unit - position.avg_cost)
                position.qty -= known
                source = "moving average"
                if position.qty <= _EPS:
                    position.qty = position.avg_cost = 0.0
            if excess and opening_leg:
                total = position.short_qty * position.short_avg + excess * net_per_unit
                position.short_qty += excess
                position.short_avg = total / position.short_qty
                source = source or "short sale"
                self.short_sales += 0 if trade.get("_history") else 1
            elif excess:
                broker_unit = abs(float(trade.get("cost") or 0.0)) / qty * rate
                realized += excess * (net_per_unit - broker_unit)
                source = "broker cost" if broker_unit > 0 else "MISSING"
                if not trade.get("_history"):
                    self.missing.append({
                        "symbol": symbol, "isin": isin, "date": str(trade["date"]),
                        "quantity": round(excess, 6), "proceeds_eur": _cents(excess * price_eur),
                        "basis": source, "assumed_cost_eur": _cents(excess * broker_unit),
                    })

        if alt_used > 0 and realized == 0:
            kz = EXEMPT
        else:
            kz = "994" if realized > 0 else "892" if realized < 0 else ""
        return _audit_row(
            trade, "STK", action, fx, rate,
            symbol=symbol, isin=isin, quantity=qty, commission_eur=commission_eur,
            old_quantity=old_qty, old_avg_cost_eur=old_avg,
            new_quantity=position.qty, new_avg_cost_eur=position.avg_cost,
            realized_pnl_eur=realized, altbestand_qty_used=alt_used, e1kv_field=kz,
            basis_source=source, premium_eur=premium,
        )

    def _split(self, split: SplitAdjustment) -> None:
        position = self.positions.get(split.isin)
        if position is None or split.ratio <= 0:
            return
        position.qty *= split.ratio
        position.avg_cost /= split.ratio
        position.alt_qty *= split.ratio
        position.short_qty *= split.ratio
        position.short_avg /= split.ratio

    def _fund(self, report: FundReport, day: str) -> list[dict[str, object]]:
        """§186 InvFG: deemed distributions are income (KZ 937) and raise the acquisition cost."""
        position = self.positions.get(report.isin)
        if position is None:
            return []
        position.is_fund = True
        held = position.qty + (position.alt_qty if position.alt_qty != float("inf") else 0.0)
        # OeKB publishes per-share figures in the fund's own currency.
        rate, fx = self.fx_provider.convert(1.0, report.currency, day, None)
        deemed_ps, correction_ps = report.deemed_income_ps * rate, report.basis_correction_ps * rate
        distribution_ps, wht_ps = report.distribution_ps * rate, report.creditable_wht_ps * rate
        note = "OeKB report"
        if report.non_reporting:
            # §186 Abs. 2 Z 3 InvFG: 90% of the yearly price gain, at least 10% of the closing price.
            in_currency = max(0.9 * (report.last_price - report.first_price), 0.1 * report.last_price)
            deemed_ps = correction_ps = in_currency * rate
            distribution_ps = wht_ps = 0.0
            note = "non-reporting fund, flat rate"
        if fx.source == "Missing FX rate fallback":
            note = fx.source
        if position.qty > 0:
            position.avg_cost += correction_ps

        base = {"date": day, "symbol": position.symbol, "isin": report.isin, "buy_sell": "FUND",
                "quantity": held, "currency": report.currency, "ecb_rate": rate, "fx_source": note}
        rows: list[dict[str, object]] = []
        if held * deemed_ps:
            rows.append({**_BLANK_ROW, **base, "category": "FUND_INC", "e1kv_field": "937",
                         "price_eur": deemed_ps, "realized_pnl_eur": held * deemed_ps})
        if held * distribution_ps:
            rows.append({**_BLANK_ROW, **base, "category": "FUND_DIST", "e1kv_field": "898",
                         "price_eur": distribution_ps, "realized_pnl_eur": held * distribution_ps})
        if held * wht_ps and rows:
            rows.append({**_BLANK_ROW, **base, "category": rows[0]["category"], "e1kv_field": "998",
                         "price_eur": -held * wht_ps})
        return rows


@dataclass
class _Lot:
    qty: float        # signed contracts
    cash_eur: float   # signed cash flow at opening: premium received > 0, paid < 0
    fee_eur: float    # signed commission, <= 0


class DerivativeProcessor:
    """Realized P&L processor for non-securitised derivatives (options, FOP).

    Per §27a Abs. 2 EStG and KZ 857 (section 1.1.2) of the BMF E1kv 2025 form:
    non-securitised derivatives WITHOUT freiwilliger Steuerabzug are taxed at the
    GENERAL TARIFF, not the 27.5% special rate, and land in KZ 857 as one signed net figure.
    KZ 892 never receives them. The expense ban of §20 Abs. 2 EStG covers special-rate income
    only, so commissions are deducted here (E1kv note 1) unless `deduct_fees` is switched off.

    Opening and closing legs are matched FIFO and each leg is converted at its own day's rate.
    Exchange options carry no ISIN, so the moving average is not mandatory (EStR Rz 6145).
    `fifoPnlRealized` is the fallback when the opening leg lies outside the supplied statements.
    """

    def __init__(self, fx_provider: ECBRateProvider, deduct_fees: bool = True, share_fees: bool = False) -> None:
        self.fx_provider = fx_provider
        self.deduct_fees = deduct_fees
        self.share_fees = share_fees
        self.lots: dict[str, deque[_Lot]] = {}
        self.premiums: dict[int, float] = {}
        self.unmatched: list[str] = []
        self.unknown_premium: list[str] = []
        self.undelivered: list[str] = []

    def process(self, trades: pd.DataFrame, stock_trades: pd.DataFrame | None = None) -> tuple[float, float, pd.DataFrame]:
        rows: list[dict[str, object]] = []
        if trades.empty:
            return 0.0, 0.0, pd.DataFrame(rows)
        deliveries = [] if stock_trades is None or stock_trades.empty else stock_trades.to_dict("records")
        for trade in trades.sort_values(["date", "datetime"], kind="stable").to_dict("records"):
            row = self._trade(trade, deliveries)
            if not trade.get("_history"):
                rows.append(row)
        pnl = [float(r["realized_pnl_eur"]) for r in rows]
        return sum(p for p in pnl if p > 0), sum(p for p in pnl if p < 0), pd.DataFrame(rows)

    def _trade(self, trade: dict[str, object], deliveries: list[dict[str, object]]) -> dict[str, object]:
        signed = float(trade["quantity"])
        qty = abs(signed)
        commission = float(trade["ibCommission"])
        fifo = float(trade["fifoPnlRealized"])
        indicator = str(trade.get("openCloseIndicator") or "").upper()
        reason = str(trade.get("closeReason") or "")
        symbol = str(trade.get("symbol", ""))
        rate, fx = self.fx_provider.convert(1.0, str(trade["currency"]), str(trade["date"]), trade.get("fxRateToBase"))
        proceeds_eur, fee_eur = float(trade["proceeds"]) * rate, commission * rate
        cash_eur = proceeds_eur + (fee_eur if self.deduct_fees else 0.0)

        lots = self.lots.setdefault(symbol, deque())
        held = sum(lot.qty for lot in lots)
        closed = min(qty, abs(held)) if held * signed < 0 else 0.0
        rest = qty - closed
        realized = 0.0
        source = ""
        premium = 0.0

        if closed > 0:
            opening_cash, opening_fee = self._take(lots, closed)
            # The commission does not follow the premium: share gains are special-rate income,
            # for which §20 Abs. 2 EStG bars every expense.
            moved = opening_cash + (opening_fee if self.share_fees else 0.0)
            settled = reason in {"ASSIGNED", "EXERCISED"}
            if settled and self._deliver(trade, held > 0, moved, deliveries):
                source, premium = "moved to shares", moved
            else:
                realized += opening_cash + (opening_fee if self.deduct_fees else 0.0) + cash_eur * closed / qty
                source = "matched legs"
                if settled:
                    self._note(self.undelivered, symbol, trade)
        if rest > _EPS:
            if "O" in indicator and (fifo == 0.0 or closed > 0):
                lots.append(_Lot(rest if signed > 0 else -rest, proceeds_eur * rest / qty, fee_eur * rest / qty))
            elif fifo != 0.0:
                realized += (fifo if self.deduct_fees else fifo - commission) * rate * rest / qty
                source = "broker FIFO"
            elif "C" in indicator:
                source = "MISSING"
                if reason in {"ASSIGNED", "EXERCISED"}:
                    self._note(self.unknown_premium, symbol, trade)
                else:
                    realized += cash_eur * rest / qty
                    self._note(self.unmatched, symbol, trade)
            else:
                lots.append(_Lot(rest if signed > 0 else -rest, proceeds_eur * rest / qty, fee_eur * rest / qty))

        return _audit_row(
            trade, str(trade.get("assetCategory") or "OPT").upper(), _trade_action(trade, signed), fx, rate,
            symbol=symbol, isin=trade.get("isin", ""), quantity=qty, commission_eur=abs(commission * rate),
            realized_pnl_eur=realized, e1kv_field="857" if realized else "",
            basis_source=source, premium_eur=premium,
        )

    @staticmethod
    def _note(target: list[str], symbol: str, trade: dict[str, object]) -> None:
        if not trade.get("_history") and symbol not in target:
            target.append(symbol)

    @staticmethod
    def _take(lots: deque[_Lot], qty: float) -> tuple[float, float]:
        cash = fee = 0.0
        while qty > _EPS and lots:
            lot = lots[0]
            used = min(qty, abs(lot.qty))
            share = used / abs(lot.qty)
            part, part_fee = lot.cash_eur * share, lot.fee_eur * share
            cash += part
            fee += part_fee
            qty -= used
            if abs(lot.qty) - used <= _EPS:
                lots.popleft()
            else:
                lot.cash_eur -= part
                lot.fee_eur -= part_fee
                lot.qty -= used if lot.qty > 0 else -used
        return cash, fee

    def _deliver(self, trade: dict[str, object], was_long: bool, premium: float, deliveries: list[dict[str, object]]) -> bool:
        """Physical exercise is no taxable event for the option: its premium changes the cost or
        the proceeds of the delivered shares (EStR Rz 6174a, 6176). Cash settlement finds no
        matching share booking and is taxed as Differenzausgleich."""
        side = "BUY" if (trade.get("putCall") == "P") != was_long else "SELL"
        strike = float(trade.get("strike") or 0.0)
        for stock in deliveries:
            if (
                stock["symbol"] == trade.get("underlying")
                and _trade_action(stock, float(stock["quantity"])) == side
                and (strike == 0.0 or abs(float(stock["tradePrice"]) - strike) < 0.005)
                and _days_apart(str(stock["date"]), str(trade["date"])) <= 3
            ):
                row = int(stock["_row"])
                self.premiums[row] = self.premiums.get(row, 0.0) + premium
                return True
        return False


_BLANK_ROW: dict[str, object] = {
    "date": "", "category": "", "symbol": "", "isin": "", "buy_sell": "", "quantity": "",
    "price_original": "", "currency": "", "ecb_rate": 1.0, "fx_source": "", "price_eur": 0.0,
    "commission_eur": 0.0, "old_quantity": "", "old_avg_cost_eur": "", "new_quantity": "",
    "new_avg_cost_eur": "", "realized_pnl_eur": 0.0, "altbestand_qty_used": 0.0, "e1kv_field": "",
    "basis_source": "", "premium_eur": 0.0, "source_country": "", "treaty_cap": None,
}


def _audit_row(trade: dict[str, object], category: str, action: str, fx: object, rate: float, **values: object) -> dict[str, object]:
    price = float(trade["tradePrice"])
    return {
        **_BLANK_ROW,
        "date": str(trade["date"]),
        "category": category,
        "buy_sell": action,
        "price_original": price,
        "currency": str(trade["currency"]),
        "ecb_rate": rate,
        "fx_source": fx.source,
        "price_eur": price * rate,
        **values,
    }


# ── aggregation ─────────────────────────────────────────────────────────────

class TaxAggregator:
    def __init__(
        self,
        fx_provider: ECBRateProvider | None = None,
        include_fees: bool = False,
        deduct_derivative_fees: bool = True,
        profile: TaxProfile | None = None,
        lending_to_tariff: bool = False,
    ) -> None:
        self.fx_provider = fx_provider or ECBRateProvider()
        self.include_fees = include_fees
        self.deduct_derivative_fees = deduct_derivative_fees or include_fees
        self.profile = profile or TaxProfile()
        self.lending_to_tariff = lending_to_tariff

    def run(
        self,
        parsed: ParsedData,
        excluded_isins: set[str] | None = None,
        altbestand_quantities: dict[str, float] | None = None,
        history: Sequence[ParsedData] = (),
        opening_positions: dict[str, OpeningPosition] | None = None,
        fund_reports: Sequence[FundReport] = (),
        splits: Sequence[SplitAdjustment] = (),
        hypothetical_sales: Sequence[dict[str, object]] = (),
    ) -> TaxResult:
        """`history` holds earlier single-year statements. They build cost basis and open option
        legs only; none of their gains, losses or income enter this year's figures."""
        excluded = {i.strip() for i in (excluded_isins or set()) if i}
        years = years_in_parsed(parsed)
        tax_year = years[-1] if years else None

        stocks = _with_history(parsed.stocks, [h.stocks for h in history])
        options = _with_history(parsed.options, [h.options for h in history])
        if hypothetical_sales:
            stocks = _append_sales(stocks, hypothetical_sales, tax_year)

        derivatives = DerivativeProcessor(self.fx_provider, self.deduct_derivative_fees, self.include_fees)
        _, _, option_audit = derivatives.process(options, stocks)
        capital = CapitalGainsProcessor(
            self.fx_provider, self.include_fees, excluded, altbestand_quantities,
            opening_positions, derivatives.premiums, fund_reports, splits, tax_year,
        )
        _, _, stock_audit = capital.process(stocks)

        fund_isins = {p.isin for p in capital.positions.values() if p.is_fund and p.isin} | {r.isin for r in fund_reports}
        replaced = {
            r.isin for r in fund_reports
            if r.distribution_ps > 0 and not r.non_reporting and (r.date or "")[:4] == str(tax_year)
        }
        frames = [
            stock_audit,
            option_audit,
            self._cash_rows(parsed.dividends, "DIV", "863", "998", "dividend", fund_isins, replaced),
            self._cash_rows(parsed.bond_interest, "BOND_INT", "863", "998", "interest"),
            self._cash_rows(parsed.bank_interest, "BANK_INT", "861", "901", "interest"),
            self._cash_rows(parsed.expenses, "FEE", NOT_DEDUCTIBLE, NOT_DEDUCTIBLE, "interest"),
        ]
        if self.lending_to_tariff:
            frames.append(self._cash_rows(parsed.pil_payments, "LENDING", "857", LENDING_WHT, "dividend"))
        frames = [f for f in frames if not f.empty]
        audit = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

        ledger = _Ledger()
        for row in audit.to_dict("records"):
            ledger.apply(row)
        tax = _compute_tax(ledger)

        net_27, net_25 = tax["net_27"], tax["net_25"]
        below = bool(tax["below_threshold"])
        used_27 = 0.0 if below else tax["gross_27"] - net_27
        used_25 = 0.0 if below else tax["gross_25"] - net_25
        tax_due = _cents(net_27 + net_25)

        tariff_tax: float | None = None
        regular: dict[str, float | bool] | None = None
        if self.profile.other_income is not None:
            tariff_tax = 0.0 if below else _cents(_tariff_tax(self.profile, ledger.tariff, tax_year))
            special_income = tax["taxable_27"] + tax["taxable_25"]
            if special_income > 0 and not below:
                regular = _regular_option(
                    self.profile, ledger.tariff, special_income,
                    tax["creditable_27"] + tax["creditable_25"], net_27 + net_25, tax_year,
                )

        stock_gain, stock_loss = ledger.stock_gain, ledger.stock_loss
        dividends, bonds = ledger.gross("DIV"), ledger.gross("BOND_INT")
        fund_dist, fund_deemed = ledger.gross("FUND_DIST"), ledger.gross("FUND_INC")
        # KZ 857 carries the SIGNED NET of non-securitised derivative gains and losses. KZ 892
        # carries ONLY foreign stock/ETF/bond Substanzverluste. KZ 998/901 carry only what is
        # creditable after the treaty cap and after loss offsetting (E1kv note 22).
        fields = {
            "994": _cents(stock_gain),
            "892": _cents(abs(stock_loss)),
            "857": _cents(ledger.tariff),
            "863": _cents(dividends + bonds),
            "898": _cents(fund_dist),
            "937": _cents(fund_deemed),
            "861": _cents(ledger.bank.gross),
            "998": _cents(tax["creditable_27"]),
            "901": _cents(tax["creditable_25"]),
        }
        non_deductible = 0.0
        if not audit.empty:
            rows = audit[audit["e1kv_field"].eq(NOT_DEDUCTIBLE)]
            non_deductible = -float(pd.to_numeric(rows["price_eur"]).sum())

        result = TaxResult(
            e1kv_fields=fields,
            category_totals={
                "Stocks": _cents(stock_gain + stock_loss),
                "Derivatives": _cents(ledger.tariff),
                "Dividends": _cents(dividends),
                "Funds": _cents(fund_dist + fund_deemed),
                "Bond Interest": _cents(bonds),
                "Bank Interest": _cents(ledger.bank.gross),
            },
            audit=audit,
            manual_processing=parsed.funds.copy(),
            pil_payments=parsed.pil_payments.copy(),
            corporate_actions=_relevant_actions(parsed, history, capital),
            prior_year_adjustments=parsed.prior_year_adjustments.copy(),
            tax_due=tax_due,
            foreign_tax_credit=_cents(used_27 + used_25),
            taxable_27=_cents(tax["taxable_27"]),
            taxable_25=_cents(tax["taxable_25"]),
            stock_gain_total=_cents(stock_gain),
            stock_loss_total=_cents(stock_loss),
            deriv_gain_total=_cents(ledger.deriv_gain),
            deriv_loss_total=_cents(ledger.deriv_loss),
            dividend_total=_cents(dividends),
            bond_interest_total=_cents(bonds),
            bank_interest_total=_cents(ledger.bank.gross),
            fund_distribution_total=_cents(fund_dist),
            fund_deemed_total=_cents(fund_deemed),
            excess_wht=_cents(tax["above_cap"] + tax["lost_to_offset"]),
            wht_above_cap=_cents(tax["above_cap"]),
            wht_lost_to_offset=_cents(tax["lost_to_offset"]),
            foreign_tax_credit_27=_cents(used_27),
            foreign_tax_credit_25=_cents(used_25),
            tariff_income=_cents(ledger.tariff),
            tariff_tax=tariff_tax,
            total_due=_cents(tax_due + (tariff_tax or 0.0)),
            regular_option=regular,
            non_deductible_total=_cents(non_deductible),
            unused_loss=_cents(max(0.0, -tax["basket_27"])),
            below_threshold=below,
            excluded_isins=sorted(excluded),
            tax_year=tax_year,
            missing_basis=capital.missing,
            positions=self._positions(capital, parsed, ledger, tax),
        )
        result.tax_timeline = self._tax_timeline(audit, tax_year)
        result.checks = _checks(parsed, result, capital, derivatives, self, fund_reports, splits, history)
        return result

    # ── cash ────────────────────────────────────────────────────────────────

    def _cash_rows(
        self,
        cash: pd.DataFrame,
        category: str,
        gross_field: str,
        tax_field: str,
        treaty_kind: str,
        fund_isins: set[str] = frozenset(),
        replaced: set[str] = frozenset(),
    ) -> pd.DataFrame:
        rows: list[dict[str, object]] = []
        if cash.empty:
            return pd.DataFrame(rows)
        for item in cash.sort_values(["date", "datetime"], kind="stable").to_dict("records"):
            amount = float(item["amount"])
            amount_eur, fx = self.fx_provider.convert(
                amount, str(item["currency"]), str(item["date"]), item.get("fxRateToBase")
            )
            isin = str(item.get("isin") or "")
            kind = str(item.get("kind") or "") or _infer_kind(item, amount)
            is_fund = treaty_kind == "dividend" and category == "DIV" and (bool(item.get("isFund")) or isin in fund_isins)
            row_category = "FUND_DIST" if is_fund else category
            country = str(item.get("sourceCountry") or "") or isin[:2]
            cap = None
            if kind == "wht":
                kz, pnl, cap = tax_field, 0.0, treaty_cap(treaty_kind, country)
            elif kind == "expense":
                kz, pnl = NOT_DEDUCTIBLE, 0.0
            else:
                kz = "898" if is_fund else gross_field
                pnl = 0.0 if kz == NOT_DEDUCTIBLE else amount_eur
            if is_fund and isin in replaced and kind != "expense":
                kz, pnl = REPLACED, 0.0
            rows.append({
                **_BLANK_ROW,
                "date": item["date"],
                "category": row_category,
                "symbol": item.get("symbol", ""),
                "isin": isin,
                "buy_sell": "CASH",
                "price_original": amount,
                "currency": item["currency"],
                "ecb_rate": fx.eur_rate,
                "fx_source": fx.source,
                "price_eur": amount_eur,
                "realized_pnl_eur": pnl,
                "e1kv_field": kz,
                "source_country": country if kind == "wht" else "",
                "treaty_cap": cap,
            })
        return pd.DataFrame(rows)

    # ── running pot ─────────────────────────────────────────────────────────

    def _tax_timeline(self, audit: pd.DataFrame, tax_year: int | None) -> pd.DataFrame:
        """Per-event running tax pot. Posts every audit row in date order to one ledger and settles
        it after each, so the pot reflects netting and credits as they accrue. The final row's
        `tax_pot` equals TaxResult.tax_due. Tariff income runs in its own `tariff_pot`, filled only
        when the profile states the other income."""
        cols = ["date", "symbol", "category", "event", "taxable_eur", "basket",
                "tax_delta", "tax_pot", "tariff_pot", "recover_eur"]
        if audit.empty:
            return pd.DataFrame(columns=cols)
        ledger = _Ledger()
        pot = tariff_pot = 0.0
        rows: list[dict[str, object]] = []
        ordered = audit.assign(_o=range(len(audit))).sort_values(["date", "_o"])
        for r in ordered.to_dict("records"):
            if not ledger.apply(r):
                continue
            kz = str(r["e1kv_field"])
            event, basket = _EVENTS.get(kz, ("Income", "27.5%"))
            if kz == "863" and r["category"] == "BOND_INT":
                event = "Bond interest"
            if kz == "857" and r["category"] == "LENDING":
                event = "Securities lending"
            tax = _compute_tax(ledger)
            new_pot = _cents(tax["net_27"] + tax["net_25"])
            if self.profile.other_income is not None:
                tariff_pot = 0.0 if tax["below_threshold"] else _cents(_tariff_tax(self.profile, ledger.tariff, tax_year))
            # A negative pot is floored at 0: this much income in it stays tax-free from here on.
            recover = max(0.0, -tax["basket_27"]) + max(0.0, -tax["basket_25"])
            taxable = r["price_eur"] if kz in {"998", "901"} else r["realized_pnl_eur"]
            rows.append({
                "date": str(r.get("date", "")),
                "symbol": str(r.get("symbol", "") or ""),
                "category": str(r.get("category", "")),
                "event": event,
                "taxable_eur": _cents(float(taxable)),
                "basket": basket,
                "tax_delta": _cents(new_pot - pot),
                "tax_pot": new_pot,
                "tariff_pot": tariff_pot,
                "recover_eur": _cents(recover),
            })
            pot = new_pot
        return pd.DataFrame(rows, columns=cols)

    # ── open positions ──────────────────────────────────────────────────────

    def _positions(
        self, capital: CapitalGainsProcessor, parsed: ParsedData, ledger: _Ledger, tax: dict[str, float],
    ) -> pd.DataFrame:
        """Engine holdings next to the broker's, with the tax effect of selling each today."""
        broker: dict[str, dict[str, object]] = {}
        if not parsed.open_positions.empty:
            held = parsed.open_positions[parsed.open_positions["assetCategory"].isin(["STK", "FUND"])]
            for p in held.to_dict("records"):
                broker[str(p["isin"] or p["symbol"])] = p
        due = tax["net_27"] + tax["net_25"]
        rows: list[dict[str, object]] = []
        for key in {**capital.positions, **broker}:
            position = capital.positions.get(key) or _Position(str(broker[key]["symbol"]), str(broker[key]["isin"]))
            mark = broker.get(key)
            alt = 0.0 if position.alt_qty == float("inf") else position.alt_qty
            quantity = position.qty + alt - position.short_qty
            if abs(quantity) <= _EPS and mark is None:
                continue
            row: dict[str, object] = {
                "symbol": position.symbol, "isin": position.isin, "is_fund": position.is_fund,
                "quantity": round(quantity, 6), "avg_cost_eur": round(position.avg_cost, 4),
                "broker_quantity": float(mark["quantity"]) if mark else None,
                "mark_price_eur": None, "unrealized_eur": None, "tax_effect_eur": None,
            }
            if mark and float(mark["markPrice"]) > 0:
                price, _ = self.fx_provider.convert(
                    float(mark["markPrice"]), str(mark["currency"]), str(mark["date"]), mark.get("fxRateToBase")
                )
                row["mark_price_eur"] = round(price, 4)
                if position.qty > 0:
                    gain = position.qty * (price - position.avg_cost)
                    trial = copy.deepcopy(ledger)
                    trial.stock_gain += max(0.0, gain)
                    trial.stock_loss += min(0.0, gain)
                    after = _compute_tax(trial)
                    row["unrealized_eur"] = _cents(gain)
                    row["tax_effect_eur"] = _cents(after["net_27"] + after["net_25"] - due)
            rows.append(row)
        return pd.DataFrame(rows)

    @staticmethod
    def export_reports(result: TaxResult, output_dir: str | Path = ".") -> dict[str, Path]:
        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        e1kv = pd.DataFrame(
            [{"E1kv_Field": kz, "Amount_EUR": amount} for kz, amount in sorted(result.e1kv_fields.items())]
        )
        year_label = str(result.tax_year) if result.tax_year else "unknown"
        paths = {
            "e1kv": output / f"E1kv_Report_{year_label}.csv",
            "audit": output / "transaction_audit.csv",
            "manual": output / "manual_processing_required.csv",
        }
        e1kv.to_csv(paths["e1kv"], index=False)
        result.audit.to_csv(paths["audit"], index=False)
        result.manual_processing.to_csv(paths["manual"], index=False)
        return paths


_EVENTS = {
    "994": ("Stock sale", "27.5%"),
    "892": ("Stock sale", "27.5%"),
    "857": ("Option close", "Tariff"),
    "863": ("Dividend", "27.5%"),
    "898": ("Fund distribution", "27.5%"),
    "937": ("Deemed fund income", "27.5%"),
    "861": ("Bank interest", "25%"),
    "998": ("Withholding tax", "credit"),
    "901": ("Withholding tax", "credit"),
}


# ── filing checks ───────────────────────────────────────────────────────────

def _checks(
    parsed: ParsedData,
    result: TaxResult,
    capital: CapitalGainsProcessor,
    derivatives: DerivativeProcessor,
    engine: TaxAggregator,
    fund_reports: Sequence[FundReport],
    splits: Sequence[SplitAdjustment],
    history: Sequence[ParsedData] = (),
) -> list[dict[str, str]]:
    """Everything that stands between these numbers and a filed return, worst first."""
    out: list[dict[str, str]] = list(parsed.notes)
    covered = {result.tax_year} if result.tax_year else set()
    for earlier in history:
        years = years_in_parsed(earlier)
        covered.update(years)
        out += [{**n, "title": f"{years[0] if years else 'Earlier'} statement: {n['title']}"} for n in earlier.notes]

    def add(severity: str, code: str, title: str, detail: str) -> None:
        out.append({"severity": severity, "code": code, "title": title, "detail": detail})

    audit = result.audit
    names = lambda items: ", ".join(sorted({str(i) for i in items if i}))  # noqa: E731

    gaps = sorted(set(range(min(covered), max(covered) + 1)) - covered) if covered else []
    if gaps:
        add("critical", "HISTORY_GAP", f"No statement for {', '.join(map(str, gaps))}",
            "Purchases, sales and splits of these years are unknown, so the average cost can be wrong.")

    missing = [m for m in result.missing_basis if m["basis"] == "MISSING"]
    if missing:
        add("critical", "MISSING_BASIS", f"No purchase found for {names(m['symbol'] for m in missing)}",
            "The full sale price is currently taxed as gain. Upload the earlier statements or enter the opening position.")
    broker = [m for m in result.missing_basis if m["basis"] == "broker cost"]
    if broker:
        add("warning", "BROKER_BASIS", f"Broker cost used for {names(m['symbol'] for m in broker)}",
            "The purchase is outside the uploaded statements. IBKR's own cost is FIFO, includes fees and is converted at "
            "the sale-day rate. Upload the earlier statements for the Austrian moving average.")
    if derivatives.unmatched:
        add("critical", "OPTION_OPENING_MISSING", f"No opening leg for {names(derivatives.unmatched)}",
            "Only the closing cash flow is counted. Upload the statement that contains the opening trade.")
    if derivatives.unknown_premium:
        add("critical", "OPTION_PREMIUM_UNKNOWN", f"Premium unknown for exercised {names(derivatives.unknown_premium)}",
            "The premium must change the cost or proceeds of the delivered shares (EStR Rz 6176). Upload the statement with the opening trade.")

    if derivatives.undelivered:
        add("warning", "OPTION_NO_DELIVERY", f"Exercised without a share booking: {names(derivatives.undelivered)}",
            "Treated as cash-settled option income. That is right for index options. For share options, add the Underlying "
            "Symbol field to the Flex Query so the premium can move into the shares.")

    if not audit.empty:
        sources = audit["fx_source"].astype(str)
        no_rate = audit[sources.eq("Missing FX rate fallback")]
        if len(no_rate):
            add("critical", "FX_MISSING", f"{len(no_rate)} row(s) converted 1:1 for lack of a rate",
                f"No ECB and no broker rate for {names(no_rate['currency'])}. Go online once so the ECB history can load.")
        fallback = audit[sources.eq("IBKR fxRateToBase fallback")]
        if len(fallback):
            add("warning", "FX_FALLBACK", f"{len(fallback)} row(s) use the broker's rate instead of the ECB's",
                f"Currencies: {names(fallback['currency'])}.")

    if not result.positions.empty:
        known = result.positions[result.positions["broker_quantity"].notna()]
        off = known[(known["quantity"] - known["broker_quantity"]).abs() > 1e-4]
        if len(off):
            add("warning", "POSITION_MISMATCH", f"Holdings differ from the broker's: {names(off['symbol'])}",
                "A purchase, transfer or split is missing. The next sale of these shares would use the wrong cost.")

    if not result.corporate_actions.empty:
        confirmed = {(s.isin, s.date) for s in splits}
        touched = [a for a in result.corporate_actions.to_dict("records") if (a["isin"], a["datetime"]) not in confirmed]
        if touched:
            add("critical", "CORPORATE_ACTION", f"Corporate action on {names(a['symbol'] for a in touched)}",
                "Splits need your confirmation; spin-offs, mergers and rights issues need the cost basis split by hand.")

    if len(parsed.funds):
        add("critical", "MANUAL_ROWS", f"{len(parsed.funds)} trade(s) left out of the calculation",
            f"Categories {names(parsed.funds['assetCategory'])} need manual treatment. See the manual queue.")

    undated = [r for r in fund_reports if not r.non_reporting and not r.date]
    if undated:
        add("critical", "FUND_REPORT_UNDATED", f"Fund report for {names(r.isin for r in undated)} has no date",
            "It is ignored until you enter the date OeKB gives for the income.")
    reported = {r.isin for r in fund_reports if (r.date or ("" if not r.non_reporting else str(result.tax_year)))[:4] == str(result.tax_year)}
    open_funds = [p for p in capital.positions.values() if p.is_fund and p.isin not in reported and p.qty > _EPS]
    if open_funds:
        add("critical", "FUND_REPORT_MISSING", f"No fund report entered for {names(p.symbol for p in open_funds)}",
            "Funds are taxed every year on undistributed income (KZ 937), even without a sale. Enter the OeKB figures under ETFs & Funds.")
    if not parsed.fund_flag_available:
        add("warning", "FUND_FLAG_MISSING", "ETFs cannot be told apart from shares",
            "Add the Sub Category field to the Flex Query. Without it ETF distributions land in KZ 863 instead of KZ 898.")
    if result.fund_distribution_total and not any(r.distribution_ps > 0 for r in fund_reports):
        add("info", "FUND_DISTRIBUTION_CASH", "KZ 898 uses the cash received",
            "For reporting funds the taxable part per OeKB can differ from the payment.")

    if len(parsed.pil_payments):
        total = pd.to_numeric(parsed.pil_payments["amount"]).sum()
        if engine.lending_to_tariff:
            add("info", "LENDING_TARIFF", "Securities-lending income counted in KZ 857",
                "§27a Abs. 2 Z 5 EStG: tariff income unless the borrower is a bank. Foreign tax withheld on it is not "
                "credited here; move that income to KZ 929 and the tax to KZ 940.")
        else:
            add("critical", "LENDING_MANUAL", f"Securities-lending income of about {total:,.2f} not included",
                "Payments in lieu and lending fees are tariff income unless the borrower is a bank (§27a Abs. 2 Z 5 EStG). "
                "Switch on \"Count lending income in KZ 857\" to include them.")
    if len(parsed.prior_year_adjustments):
        add("warning", "PRIOR_YEAR", f"{len(parsed.prior_year_adjustments)} correction(s) belong to an earlier year",
            "They were booked now but change an earlier return. They are left out here.")

    if len(parsed.stocks) and "settleDate" in parsed.stocks:
        late = parsed.stocks[
            parsed.stocks["settleDate"].astype(str).str[:4].gt(parsed.stocks["date"].astype(str).str[:4])
            & parsed.stocks["buySell"].eq("SELL")
        ]
        if len(late):
            add("warning", "YEAR_BOUNDARY", f"Sale of {names(late['symbol'])} settled in the next year",
                "The engine uses the trade date. Under the cash-receipt rule (§19 EStG) the settlement date can decide the year.")
    if capital.short_sales:
        add("warning", "SHORT_SALE", f"{capital.short_sales} short sale(s) of shares",
            "Taxed when covered, as gain or loss in KZ 994/892. The guidelines do not address this case explicitly.")
    unlimited = [p for p in capital.positions.values() if p.alt_qty == float("inf") and p.qty > _EPS]
    if unlimited:
        add("critical", "ALTBESTAND_NEW_UNITS", f"New purchases of pre-2011 holding {names(p.symbol for p in unlimited)}",
            "Units bought after 2010 are never exempt. Enter the exact Altbestand quantity.")

    if result.tariff_income > 0 and result.tariff_tax is None:
        add("critical", "TARIFF_NOT_PRICED", f"EUR {result.tariff_income:,.2f} of tariff income has no tax yet",
            "Enter your other taxable income. Options are taxed at your personal rate, so the amount due above excludes them.")
    if result.tariff_income < 0:
        add("info", "TARIFF_LOSS", f"Option loss of EUR {-result.tariff_income:,.2f} has no effect",
            "It offsets neither share gains nor other income (§27 Abs. 8 Z 3 and Z 4 EStG) and cannot be carried forward.")
    if result.tax_year and result.tax_year not in TARIFF:
        add("warning", "TARIFF_YEAR", f"No tariff on file for {result.tax_year}",
            f"Bracket limits of {tariff_year(result.tax_year)} are used.")
    if result.unused_loss:
        add("info", "UNUSED_LOSS", f"EUR {result.unused_loss:,.2f} of losses stay unused",
            "Losses expire on 31 December. There is no carry-forward for private investors.")

    if result.wht_above_cap:
        irish = not audit.empty and (audit["e1kv_field"].eq("901") & audit["source_country"].eq("IE")).any()
        add("warning", "WHT_RECLAIM", f"EUR {result.wht_above_cap:,.2f} of foreign tax must be reclaimed abroad",
            "It exceeds the treaty rate, so Austria does not credit it." + (
                " For IBKR Ireland's 20% on credit interest, Austrian residents are entitled to 0% with Form 8-3-6." if irish else ""))
    if result.wht_lost_to_offset:
        add("info", "WHT_LOST", f"EUR {result.wht_lost_to_offset:,.2f} of foreign tax credit is lost to losses",
            "Income consumed by losses carries no credit (E1kv note 22).")
    if result.non_deductible_total:
        add("info", "NOT_DEDUCTIBLE", f"EUR {result.non_deductible_total:,.2f} of fees and margin interest not deducted",
            "§20 Abs. 2 EStG bars expenses for income taxed at the special rate.")
    if result.below_threshold:
        add("info", "BELOW_THRESHOLD", "Capital income is within the EUR 22 exemption",
            "§39 Abs. 1 EStG: nothing is due and nothing needs to be declared.")

    foreign = not audit.empty and audit["currency"].astype(str).str.upper().ne("EUR").any()
    if foreign:
        add("warning", "FX_CASH_GAINS", "Currency gains on foreign cash are not calculated",
            "Spending or converting a USD balance is a taxable exchange (EStR Rz 6201b, KZ 865 at 25%, losses KZ 892).")
    if result.bank_interest_total > 0:
        add("info", "BROKER_INTEREST_RATE", "Broker interest is taxed at 25%",
            "§27a Abs. 1 Z 1 EStG names credit institutions. If the paying entity is an investment firm, the tariff may apply.")

    order = {"critical": 0, "warning": 1, "info": 2}
    return sorted(out, key=lambda c: order[c["severity"]])


# ── E1kv simulator ──────────────────────────────────────────────────────────

# Official layout of BMF E1kv 2025 (27.06.2025). Drives both the simulator math and its form.
# (Kennzahl, column): column "kest" = mit KESt-Abzug, "none" = ohne KESt-Abzug.
E1KV_FORM: list[dict[str, object]] = [
    {"id": "1.1", "title": "Income taxed at the general tariff", "rows": [
        {"label": "Silent partnership", "none": "856"},
        {"label": "Other tariff income: private loans, non-securitised derivatives", "none": "857", "signed": True},
        {"label": "Tariff income with creditable foreign tax", "none": "929"},
        {"label": "Foreign tax on KZ 929", "none": "940"},
    ]},
    {"id": "1.2", "title": "Special rate, no loss offset", "rows": [
        {"label": "Bank deposit interest (25%)", "kest": "860", "none": "861"},
        {"label": "Private foundation payments (27.5%)", "kest": "858", "none": "859"},
        {"label": "Bonds bought before 1 April 2012 (27.5%)", "kest": "934", "none": "935"},
    ]},
    {"id": "1.3.1", "title": "Dividends and bond interest", "rows": [
        {"label": "Income from capital (27.5%)", "kest": "862", "none": "863"},
    ]},
    {"id": "1.3.2", "title": "Realised gains: shares, bonds, fund units", "rows": [
        {"label": "Gains 27.5%", "kest": "981", "none": "994"},
        {"label": "Gains 25% (foreign currency balances)", "kest": "864", "none": "865"},
        {"label": "Losses", "kest": "891", "none": "892"},
    ]},
    {"id": "1.3.3", "title": "Securitised derivatives", "rows": [
        {"label": "Gains 27.5%", "kest": "982", "none": "995"},
        {"label": "Gains 25%", "kest": "893", "none": "894"},
        {"label": "Losses", "kest": "895", "none": "896"},
    ]},
    {"id": "1.3.4", "title": "Investment funds", "rows": [
        {"label": "Distributions 27.5%", "kest": "897", "none": "898"},
        {"label": "Deemed distributions 27.5%", "kest": "936", "none": "937"},
    ]},
    {"id": "1.3.5", "title": "Cryptocurrencies", "rows": [
        {"label": "Current income", "kest": "171", "none": "172"},
        {"label": "Realised gains", "kest": "173", "none": "174"},
        {"label": "Losses", "kest": "175", "none": "176"},
    ]},
    {"id": "1.4–1.7", "title": "Taxes already paid", "rows": [
        {"label": "Austrian KESt withheld", "kest": "899"},
        {"label": "Liechtenstein settlement tax", "none": "942"},
        {"label": "Creditable foreign tax, 27.5% income", "kest": "984", "none": "998"},
        {"label": "Creditable foreign tax, 25% income", "kest": "900", "none": "901"},
    ]},
]

_SIM_GAINS_275 = ("862", "863", "981", "994", "982", "995", "897", "898", "936", "937", "171", "172", "173", "174")
_SIM_GAINS_25 = ("864", "865", "893", "894")
_SIM_LOSSES = ("891", "892", "895", "896", "175", "176")
_SIM_SIGNED = {"857"}


def simulate_e1kv(fields: dict[str, float], profile: TaxProfile, year: int | None, credit_income: float | None = None) -> dict[str, object]:
    """Tax on a filled-in E1kv. Amounts are entered as on paper: losses as positive numbers.

    `credit_income` is the part of the 27.5% income that carried the KZ 984/998 tax. When left out
    it is derived from the usual 15% treaty rate."""
    known = {str(row[c]) for section in E1KV_FORM for row in section["rows"] for c in ("kest", "none") if c in row}
    unknown = sorted(set(fields) - known)
    if unknown:
        raise ValueError(f"Unknown Kennzahl: {', '.join(unknown)}")
    kz = {k: float(fields.get(k) or 0.0) for k in known}
    notes: list[str] = []
    for k in sorted(known - _SIM_SIGNED):
        if kz[k] < 0:
            kz[k] = -kz[k] if k in _SIM_LOSSES else 0.0
            notes.append(f"KZ {k} takes positive amounts only; " + ("the sign was dropped." if k in _SIM_LOSSES else "the negative value was ignored."))
    total = lambda names: sum(kz[n] for n in names)  # noqa: E731

    # 1.3 — loss offset. Order: 27.5% income without credit, 25% gains, then credit-bearing income.
    gains_275, gains_25, losses = total(_SIM_GAINS_275), total(_SIM_GAINS_25), total(_SIM_LOSSES)
    credit_275 = kz["984"] + kz["998"]
    bearing = credit_275 / DEFAULT_TREATY_CAP if credit_income is None else max(0.0, credit_income)
    bearing = min(bearing, gains_275)
    left = losses
    plain = gains_275 - bearing
    used = min(left, plain); plain -= used; left -= used
    used = min(left, gains_25); gains_25_net = gains_25 - used; left -= used
    used = min(left, bearing); bearing_net = bearing - used; left -= used
    taxable_275 = plain + bearing_net
    allowed_275 = min(credit_275 * (bearing_net / bearing) if bearing > 0 else 0.0, bearing_net * KEST_RATE)
    if credit_275 - allowed_275 > 0.005:
        notes.append(f"Only EUR {allowed_275:,.2f} of KZ 984/998 is creditable: losses or the Austrian tax limit it (note 22).")

    # 1.2 — never offset.
    bank = kz["860"] + kz["861"]
    foundation = total(("858", "859", "934", "935"))
    credit_25 = kz["900"] + kz["901"]
    allowed_25 = min(credit_25, (bank + gains_25_net) * KEST_RATE_BANK)
    if credit_25 - allowed_25 > 0.005:
        notes.append(f"Only EUR {allowed_25:,.2f} of KZ 900/901 is creditable.")

    # 1.1 — tariff.
    tariff_income = max(0.0, kz["857"] + kz["929"]) + kz["856"]
    if kz["857"] + kz["929"] < 0:
        notes.append("The loss in KZ 857 has no effect: it offsets neither other capital income nor other income.")

    special_income = taxable_275 + foundation + bank + gains_25_net
    below = 0.0 < special_income + tariff_income <= FREIGRENZE_CAPITAL
    tax_275 = (taxable_275 + foundation) * KEST_RATE
    tax_25 = (bank + gains_25_net) * KEST_RATE_BANK
    credits = allowed_275 + allowed_25
    special_tax = tax_275 + tax_25 - credits
    priced = profile.other_income is not None
    tariff_tax = _tariff_tax(profile, tariff_income, year) if priced else None
    tariff_credit = min(kz["940"], (tariff_tax or 0.0) * max(0.0, kz["929"]) / tariff_income) if tariff_income > 0 else 0.0
    regular = None
    if priced and special_income > 0 and not below:
        regular = _regular_option(profile, tariff_income, special_income, credits, special_tax, year)
    if below:
        special_tax, tax_275, tax_25, credits, tariff_credit = 0.0, 0.0, 0.0, 0.0, 0.0
        tariff_tax = 0.0 if priced else None
        notes.append("Capital income of up to EUR 22 a year stays untaxed (§39 Abs. 1 EStG).")
    if tariff_income > 0 and not priced and not below:
        notes.append("Enter your other taxable income to price the tariff income.")
    if left > 0.005:
        notes.append(f"EUR {left:,.2f} of losses stay unused and expire at year end.")
    if year is not None and year not in TARIFF:
        notes.append(f"No tariff on file for {year}; {tariff_year(year)} is used.")

    withheld = kz["899"] + kz["942"]
    balance = special_tax + (tariff_tax or 0.0) - tariff_credit - withheld
    money = lambda v: None if v is None else _cents(v)  # noqa: E731
    return {
        "taxable_275": money(taxable_275 + foundation),
        "taxable_25": money(bank + gains_25_net),
        "tariff_income": money(tariff_income),
        "tax_275": money(tax_275),
        "tax_25": money(tax_25),
        "tariff_tax": money(tariff_tax),
        "credits": money(credits + tariff_credit),
        "withheld": money(withheld),
        "balance": money(balance),
        "assessed": _full_euro(balance),
        "losses_used": money(losses - left),
        "losses_unused": money(left),
        "below_threshold": below,
        "regular_option": regular,
        "marginal_rate": marginal_rate(_assessed_income(profile, profile.other_nonwage + tariff_income), year) if priced else None,
        "notes": notes,
    }


def _cents(amount: float) -> float:
    """Commercial rounding. round() would turn 37.035 into 37.03 (binary representation)."""
    sign = -1.0 if amount < 0 else 1.0
    return sign * int(abs(amount) * 100 + 0.5 + 1e-7) / 100 + 0.0


def _full_euro(amount: float) -> int:
    """§39 Abs. 3 EStG: below 0.50 down, from 0.50 up."""
    sign = -1 if amount < 0 else 1
    return sign * int(abs(amount) + 0.5 + 1e-9)


# ── helpers ─────────────────────────────────────────────────────────────────

def years_in_parsed(parsed: ParsedData) -> list[int]:
    """Distinct calendar years across all trades + cash. Used to enforce one tax year per
    statement (§27a EStG — no Verlustvortrag across years for private investors)."""
    frames = [
        parsed.stocks, parsed.options, parsed.funds, parsed.dividends, parsed.bond_interest,
        parsed.bank_interest, parsed.cash_other, parsed.pil_payments, parsed.expenses,
    ]
    years: set[int] = set()
    for df in frames:
        if df.empty or "date" not in df.columns:
            continue
        for raw in df["date"].dropna().astype(str):
            head = raw[:4]
            if head.isdigit():
                years.add(int(head))
    return sorted(years)


def _relevant_actions(parsed: ParsedData, history: Sequence[ParsedData], capital: CapitalGainsProcessor) -> pd.DataFrame:
    """This year's corporate actions plus earlier ones on shares still held or traded this year."""
    current = set(parsed.stocks["isin"]) if not parsed.stocks.empty else set()
    current |= {p.isin for p in capital.positions.values() if p.qty > _EPS or p.short_qty > _EPS}
    earlier = [h.corporate_actions[h.corporate_actions["isin"].isin(current)] for h in history if not h.corporate_actions.empty]
    frames = [f for f in [*earlier, parsed.corporate_actions] if not f.empty]
    return pd.concat(frames, ignore_index=True) if frames else parsed.corporate_actions.copy()


def _with_history(current: pd.DataFrame, earlier: Sequence[pd.DataFrame]) -> pd.DataFrame:
    frames = [df.assign(_history=True) for df in earlier if not df.empty]
    if not current.empty:
        frames.append(current.assign(_history=False))
    if not frames:
        return current
    merged = pd.concat(frames, ignore_index=True)
    return merged.assign(_row=range(len(merged)))


def _append_sales(stocks: pd.DataFrame, sales: Sequence[dict[str, object]], year: int | None) -> pd.DataFrame:
    """Planned sales as synthetic 31 December trades, so the planner uses the real engine."""
    day = f"{year}1231"
    start = len(stocks)
    rows = [
        {
            "date": day, "datetime": f"{day};235900", "currency": "EUR", "fxRateToBase": 1.0,
            "assetCategory": "STK", "symbol": s.get("symbol", ""), "isin": s.get("isin", ""),
            "quantity": -abs(float(s["quantity"])), "tradePrice": float(s["price_eur"]), "proceeds": 0.0,
            "ibCommission": 0.0, "openCloseIndicator": "C", "cost": 0.0, "fifoPnlRealized": 0.0,
            "buySell": "SELL", "isFund": False, "_history": False, "_row": start + i,
        }
        for i, s in enumerate(sales) if float(s["quantity"]) > 0
    ]
    planned = pd.DataFrame(rows)
    return planned if stocks.empty else pd.concat([stocks, planned], ignore_index=True) if rows else stocks


def _infer_kind(item: dict[str, object], amount: float) -> str:
    """For parsers that leave `kind` blank. WHT is sign-agnostic when typed, so reversals net."""
    type_ = str(item.get("type", "")).strip().lower()
    text = f"{type_} {item.get('description', '')}".lower()
    return "wht" if type_ == "withholding tax" or ("withholding" in text and amount < 0) else "income"


def _days_apart(a: str, b: str) -> int:
    try:
        return abs((datetime.strptime(a[:8], "%Y%m%d") - datetime.strptime(b[:8], "%Y%m%d")).days)
    except ValueError:
        return 9999


def _trade_action(trade: dict | pd.Series, signed_qty: float) -> str:
    buy_sell = str(trade.get("buySell", "")).upper()
    if buy_sell in {"BUY", "SELL"}:
        return buy_sell
    return "BUY" if signed_qty > 0 else "SELL"
