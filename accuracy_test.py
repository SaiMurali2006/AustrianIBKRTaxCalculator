"""Golden and property tests. Every expected figure is worked out by hand from the cited rule, never copied from the engine."""

from __future__ import annotations

import inspect
import random
import sys
import tempfile
from datetime import date
from fractions import Fraction
from pathlib import Path

from currency_provider import ECBRateProvider, FxRate
from models import FundReport, OpeningPosition, SplitAdjustment, TaxProfile
from parsers import get_parser
from tax_engine import E1KV_FORM, TaxAggregator, simulate_e1kv, years_in_parsed
from tax_tables import TARIFF, income_tax

PARSE = get_parser("IBKR Flex XML")


class FixedFx(ECBRateProvider):
    """Deterministic rates: {(currency, YYYYMMDD) or currency: EUR per unit}."""

    def __init__(self, rates: dict | None = None) -> None:
        self.table = rates or {}

    def get_rate(self, currency, trade_date, fallback_fx_to_base=None) -> FxRate:
        if currency == "EUR":
            return FxRate(date(2025, 1, 1), "EUR", 1.0, "EUR base")
        rate = self.table.get((currency, str(trade_date)), self.table.get(currency))
        return FxRate(date(2025, 1, 1), currency, rate or 1.0, "ECB" if rate else "Missing FX rate fallback")


def trade(cat, sym, isin, day, qty, price, oc="", *, fifo=0, comm=0, cur="EUR", cost=0, mult=1, **extra) -> str:
    attrs = " ".join(f'{k}="{v}"' for k, v in extra.items())
    side = "BUY" if qty > 0 else "SELL"
    stamp = day if ";" in day else f"{day};100000"
    return (f'<Trade currency="{cur}" fxRateToBase="1" assetCategory="{cat}" symbol="{sym}" isin="{isin}" dateTime="{stamp}" '
            f'quantity="{qty}" tradePrice="{price}" proceeds="{-qty * price * mult}" ibCommission="{comm}" '
            f'openCloseIndicator="{oc}" cost="{cost}" fifoPnlRealized="{fifo}" buySell="{side}" {attrs}/>')


def cash(text, type_, amount, isin="", day="20250601", cur="EUR", **extra) -> str:
    attrs = " ".join(f'{k}="{v}"' for k, v in extra.items())
    return (f'<CashTransaction currency="{cur}" fxRateToBase="1" symbol="X" description="{text}" isin="{isin}" '
            f'dateTime="{day}" amount="{amount}" type="{type_}" {attrs}/>')


def statement(trades="", cashes="", more="") -> object:
    return PARSE((f"<FlexQueryResponse><FlexStatements><FlexStatement><Trades>{trades}</Trades><CashTransactions>{cashes}"
                  f"</CashTransactions>{more}</FlexStatement></FlexStatements></FlexQueryResponse>").encode())


def run(trades="", cashes="", more="", *, fx=None, engine=None, **options):
    return TaxAggregator(fx or FixedFx(), **(engine or {})).run(statement(trades, cashes, more), **options)


def near(actual: float, expected: float, label: str = "", tol: float = 0.006) -> None:
    assert actual is not None and abs(actual - expected) <= tol, f"{label}: expected {expected}, got {actual}"


def codes(result) -> set[str]:
    return {c["code"] for c in result.checks}


LOSS_1000 = trade("STK", "L", "DE1", "20250102", 10, 200, "O") + trade("STK", "L", "DE1", "20250301", -10, 100, "C")


# ── acquisition cost ────────────────────────────────────────────────────────

def test_purchase_in_earlier_statement_gives_the_cost():
    earlier = statement(trade("STK", "A", "US1", "20240301", 100, 100, "O"))
    r = run(trade("STK", "A", "US1", "20250301", -100, 110, "C"), history=[earlier])
    near(r.e1kv_fields["994"], 1000)
    near(r.tax_due, 275)
    assert "MISSING_BASIS" not in codes(r)
    assert set(r.audit["date"]) == {"20250301"}, "history must not appear in this year's audit"


def test_history_income_never_enters_the_year():
    earlier = statement(LOSS_1000.replace("2025", "2024"), cash("D", "Dividends", 500, "US1", "20240601"))
    r = run(trade("STK", "A", "US1", "20250102", 1, 100, "O") + trade("STK", "A", "US1", "20250202", -1, 200, "C"), history=[earlier])
    assert r.e1kv_fields["892"] == 0 and r.e1kv_fields["863"] == 0
    near(r.tax_due, 27.5)


def test_opening_position_gives_the_cost():
    r = run(trade("STK", "A", "US1", "20250301", -100, 110, "C"), opening_positions={"US1": OpeningPosition(100, 100)})
    near(r.tax_due, 275)


def test_missing_purchase_uses_broker_cost_and_is_flagged():
    r = run(trade("STK", "A", "US1", "20250301", -100, 110, "C", cost=-10000))
    near(r.tax_due, 275)
    assert "BROKER_BASIS" in codes(r)
    r = run(trade("STK", "A", "US1", "20250301", -100, 110, "C"))
    assert "MISSING_BASIS" in codes(r) and r.missing_basis[0]["quantity"] == 100


def test_average_runs_per_isin():
    r = run(trade("STK", "VUSA", "IE1", "20250102", 10, 100, "O") + trade("STK", "VUSD", "IE1", "20250301", -10, 120, "C"))
    near(r.tax_due, 55)


def test_moving_average_in_euro_at_each_days_rate():
    fx = FixedFx({("USD", "20250102"): 0.9, ("USD", "20250202"): 0.8, ("USD", "20250302"): 0.85})
    r = run(trade("STK", "A", "US1", "20250102", 10, 100, "O", cur="USD") + trade("STK", "A", "US1", "20250202", 30, 110, "O", cur="USD")
            + trade("STK", "A", "US1", "20250302", -20, 130, "C", cur="USD"), fx=fx)
    # average (10×90 + 30×88)/40 = 88.50; sale 20 × (110.50 − 88.50) = 440
    near(r.e1kv_fields["994"], 440)


def test_share_fees_never_deducted_by_default():
    legs = trade("STK", "A", "US1", "20250102", 10, 100, "O", comm=-5) + trade("STK", "A", "US1", "20250302", -10, 120, "C", comm=-5)
    near(run(legs).e1kv_fields["994"], 200)
    near(run(legs, engine={"include_fees": True}).e1kv_fields["994"], 190)


def test_short_sale_taxed_on_cover():
    r = run(trade("STK", "S", "US1", "20250102", -10, 100, "O") + trade("STK", "S", "US1", "20250301", 10, 80, "C"))
    near(r.tax_due, 55)
    assert "SHORT_SALE" in codes(r)
    r = run(trade("STK", "S", "US1", "20250102", -10, 100, "O") + trade("STK", "S", "US1", "20250301", 10, 130, "C"))
    near(r.e1kv_fields["892"], 300)


def test_confirmed_split_rescales_the_average():
    legs = trade("STK", "A", "US1", "20250102", 10, 400, "O") + trade("STK", "A", "US1", "20250801", -40, 110, "C")
    action = '<CorporateActions><CorporateAction type="FS" symbol="A" isin="US1" description="A(US1) SPLIT 4 FOR 1 (A, A INC, US1)" dateTime="20250610;202500"/></CorporateActions>'
    parsed = statement(legs, more=action)
    near(float(parsed.corporate_actions.iloc[0]["splitRatio"]), 4)
    r = TaxAggregator(FixedFx()).run(parsed)
    assert "CORPORATE_ACTION" in codes(r)
    r = TaxAggregator(FixedFx()).run(parsed, splits=[SplitAdjustment("US1", "20250610;202500", 4)])
    near(r.e1kv_fields["994"], 400)   # 40 × (110 − 100)
    assert "CORPORATE_ACTION" not in codes(r) and not r.missing_basis


def test_split_in_an_earlier_statement():
    action = '<CorporateActions><CorporateAction type="FS" symbol="N" isin="US1" description="N(US1) SPLIT 10 FOR 1" dateTime="20240607;202500"/></CorporateActions>'
    past = [statement(trade("STK", "N", "US1", "20230301", 10, 400, "O")), statement(trade("STK", "N", "US1", "20240301", 10, 800, "O"), more=action)]
    sale = trade("STK", "N", "US1", "20250301", -100, 120, "C")
    assert "CORPORATE_ACTION" in codes(run(sale, history=past))
    r = run(sale, history=past, splits=[SplitAdjustment("US1", "20240607;202500", 10)])
    near(r.e1kv_fields["994"], 6000)   # 200 shares at 60 after the split; 100 × (120 − 60)
    assert not {"CORPORATE_ACTION", "MISSING_BASIS", "HISTORY_GAP"} & codes(r)


def test_missing_year_is_critical():
    past = [statement(trade("STK", "N", "US1", "20230301", 10, 400, "O"))]
    assert "HISTORY_GAP" in codes(run(trade("STK", "N", "US1", "20250301", -10, 500, "C"), history=past))


def test_altbestand_new_units_flagged():
    r = run(trade("STK", "A", "US1", "20250102", 10, 100, "O"), excluded_isins={"US1"})
    assert "ALTBESTAND_NEW_UNITS" in codes(r)


# ── options ─────────────────────────────────────────────────────────────────

def test_option_gain_not_offset_by_share_loss():
    r = run(LOSS_1000 + trade("OPT", "O1", "", "20250401", 1, 0, "C", fifo=1000),
            engine={"profile": TaxProfile(other_income=50_000, employee=False)})
    assert r.tax_due == 0 and r.unused_loss == 1000
    near(r.tariff_tax, 400)           # 50,000–51,000 lies in the 40% bracket of 2025
    near(r.total_due, 400)


def test_option_income_unpriced_without_profile():
    r = run(trade("OPT", "O1", "", "20250401", 1, 0, "C", fifo=1000))
    assert r.tariff_tax is None and r.tax_due == 0 and "TARIFF_NOT_PRICED" in codes(r)


def test_option_commissions_deductible():
    legs = trade("OPT", "O1", "", "20250301", 1, 2, "O", mult=100, comm=-1) + trade("OPT", "O1", "", "20250401", -1, 5, "C", mult=100, comm=-1)
    near(run(legs).e1kv_fields["857"], 298)
    near(run(legs, engine={"deduct_derivative_fees": False}).e1kv_fields["857"], 300)
    near(run(trade("OPT", "O1", "", "20250401", 1, 0, "C", fifo=900, comm=-100)).e1kv_fields["857"], 900)


def test_option_break_even():
    r = run(trade("OPT", "O1", "", "20250301", -1, 2, "O", mult=100) + trade("OPT", "O1", "", "20250401", 1, 2, "C", mult=100))
    assert r.e1kv_fields["857"] == 0


def test_option_legs_use_their_own_rates():
    fx = FixedFx({("USD", "20250301"): 0.96, ("USD", "20250901"): 0.85})
    r = run(trade("OPT", "O1", "", "20250301", 1, 10, "O", mult=100, cur="USD")
            + trade("OPT", "O1", "", "20250901", -1, 12, "C", mult=100, cur="USD", fifo=200), fx=fx)
    near(r.e1kv_fields["857"], 1200 * 0.85 - 1000 * 0.96)   # +60 EUR, not 200 USD × 0.85 = 170


def test_option_expiry_and_partial_close():
    r = run(trade("OPT", "O1", "", "20250301", -3, 1, "O", mult=100) + trade("OPT", "O1", "", "20250401", 1, 0.4, "C", mult=100)
            + trade("OPT", "O1", "", "20250620", 2, 0, "C", mult=100, notes="Ep"))
    near(r.e1kv_fields["857"], 260)   # (100 − 40) + 200


def _delivery(right: str, contracts: int, reason: str, shares: int):
    option = f"U     250321{right}00050000"
    opt = trade("OPT", option, "", "20250102", contracts, 3, "O", mult=100) + trade("OPT", option, "", "20250321", -contracts, 0, "C", mult=100, notes=reason)
    return opt + trade("STK", "U", "US1", "20250321", shares, 50, "O" if shares > 0 else "C", notes=reason)


def test_exercise_moves_the_premium_into_the_shares():
    """EStR Rz 6174a and 6176, all four sides. Premium 300 = 3.00 × 100."""
    sell = trade("STK", "U", "US1", "20250401", -100, 50, "C")
    near(run(_delivery("P", -1, "A", 100) + sell).e1kv_fields["994"], 300, "short put assigned")
    near(run(_delivery("C", 1, "Ex", 100) + sell).e1kv_fields["892"], 300, "long call exercised")
    hold = {"opening_positions": {"US1": OpeningPosition(100, 50)}}
    near(run(_delivery("C", -1, "A", -100), **hold).e1kv_fields["994"], 300, "short call assigned")
    near(run(_delivery("P", 1, "Ex", -100), **hold).e1kv_fields["892"], 300, "long put exercised")
    assert run(_delivery("P", -1, "A", 100) + sell).e1kv_fields["857"] == 0


def test_option_commission_stays_out_of_the_shares():
    """§20 Abs. 2 EStG: the premium moves into the share cost, its commission does not."""
    option = "U     250321P00050000"
    legs = (trade("OPT", option, "", "20250102", -1, 3, "O", mult=100, comm=-7) + trade("OPT", option, "", "20250321", 1, 0, "C", mult=100, notes="A")
            + trade("STK", "U", "US1", "20250321", 100, 50, "O", notes="A") + trade("STK", "U", "US1", "20250401", -100, 50, "C"))
    near(run(legs).e1kv_fields["994"], 300)
    near(run(legs, engine={"include_fees": True}).e1kv_fields["994"], 293)


def test_cash_settled_exercise_is_option_income():
    r = run(trade("OPT", "SPX   250321C05000000", "", "20250102", 1, 30, "O", mult=100)
            + trade("OPT", "SPX   250321C05000000", "", "20250321", -1, 80, "C", mult=100, notes="Ex"))
    near(r.e1kv_fields["857"], 5000)
    assert "OPTION_NO_DELIVERY" in codes(r)


# ── foreign tax ─────────────────────────────────────────────────────────────

def test_cap_applies_per_payer():
    r = run(cashes=cash("NESN DIV", "Dividends", 100, "CH1") + cash("NESN DIV - CH TAX", "Withholding Tax", -35, "CH1")
            + cash("ULVR DIV", "Dividends", 1000, "GB1"))
    near(r.e1kv_fields["998"], 15)
    near(r.wht_above_cap, 20)
    near(r.tax_due, 1100 * 0.275 - 15)


def test_treaty_rate_follows_the_withholding_country():
    adr = cash("TSM CASH DIVIDEND", "Dividends", 100, "US8740391003") + cash("TSM CASH DIVIDEND - TW TAX", "Withholding Tax", -21, "US8740391003")
    near(run(cashes=adr).e1kv_fields["998"], 10)   # Taiwan 10%, not the 15% of the US ISIN


def test_losses_reduce_the_credit():
    legs = trade("STK", "L", "DE1", "20250102", 10, 100, "O") + trade("STK", "L", "DE1", "20250301", -10, 10, "C")
    div = cash("KO DIV", "Dividends", 1000, "US1") + cash("KO DIV - US TAX", "Withholding Tax", -150, "US1")
    r = run(legs, div)
    near(r.e1kv_fields["998"], 15)       # 100 of 1,000 survives the 900 loss
    near(r.tax_due, 27.5 - 15)
    near(r.wht_lost_to_offset, 135)


def test_losses_hit_uncredited_income_first():
    div = cash("KO DIV", "Dividends", 1000, "US1") + cash("KO DIV - US TAX", "Withholding Tax", -150, "US1") + cash("ULVR DIV", "Dividends", 1000, "GB1")
    r = run(LOSS_1000, div)
    near(r.e1kv_fields["998"], 150)
    near(r.tax_due, 125)


def test_refund_is_not_a_credit():
    r = run(cashes=cash("KO DIV", "Dividends", 1000, "US1") + cash("KO DIV - US TAX", "Withholding Tax", 50, "US1"))
    assert r.e1kv_fields["998"] == 0
    near(r.tax_due, 275)


def test_irish_tax_on_credit_interest():
    r = run(cashes=cash("EUR CREDIT INT FOR MAY-2025", "Broker Interest Received", 100)
            + cash("WITHHOLDING @ 20% ON CREDIT INT FOR MAY-2025", "Withholding Tax", -20))
    assert r.e1kv_fields["861"] == 100 and r.e1kv_fields["901"] == 0 and r.e1kv_fields["863"] == 0
    near(r.wht_above_cap, 20)
    near(r.tax_due, 25)


# ── classification ──────────────────────────────────────────────────────────

def test_fees_and_margin_interest_not_deducted():
    r = run(cashes=cash("BABA CASH DIVIDEND", "Dividends", 100, "US1") + cash("BABA CASH DIVIDEND - FEE", "Other Fees", -5, "US1")
            + cash("CREDIT INT", "Broker Interest Received", 100) + cash("DEBIT INT", "Broker Interest Paid", -80))
    assert r.e1kv_fields["863"] == 100 and r.e1kv_fields["861"] == 100
    near(r.non_deductible_total, 85)


def test_every_cash_row_lands_in_one_bucket():
    texts = ["XYZ SH BEN INTEREST CASH DIVIDEND", "WITHHOLDING @ 20% ON CREDIT INT", "TLT TREASURY BOND ETF CASH DIVIDEND - US TAX",
             "PAYMENT IN LIEU OF DIVIDEND - US TAX", "SYEP INTEREST", "FEE FOR DIVIDEND", "PURCHASE ACCRUED INT", "", "GARBAGE"]
    types = ["Dividends", "Withholding Tax", "Broker Interest Received", "Broker Interest Paid", "Bond Interest Received",
             "Bond Interest Paid", "Payment In Lieu Of Dividends", "Other Fees", "Other Income", "Deposits/Withdrawals", ""]
    rows = "".join(cash(x, t, 1, "US1") for x in texts for t in types)
    p = statement(cashes=rows)
    buckets = [p.dividends, p.bond_interest, p.bank_interest, p.pil_payments, p.expenses, p.cash_other, p.prior_year_adjustments]
    assert sum(len(b) for b in buckets) == len(texts) * len(types)


def test_dividend_mentioning_interest_counts_once():
    near(run(cashes=cash("XYZ SH BEN INTEREST CASH DIVIDEND", "Dividends", 100, "US1")).e1kv_fields["863"], 100)


def test_lending_income_opt_in():
    rows = cash("PAYMENT IN LIEU OF DIVIDEND", "Payment In Lieu Of Dividends", 40, "US1") + cash("USD SYEP INTEREST", "Broker Interest Received", 10)
    r = run(cashes=rows)
    assert not any(r.e1kv_fields.values()) and "LENDING_MANUAL" in codes(r)
    near(run(cashes=rows, engine={"lending_to_tariff": True}).e1kv_fields["857"], 50)


def test_prior_year_correction_left_out():
    p = statement(cashes=cash("KO DIV", "Dividends", 100, "US1", "20250601", reportDate="20250601")
                  + cash("KO DIV - US TAX", "Withholding Tax", 30, "US1", "20240601", reportDate="20250214"))
    assert years_in_parsed(p) == [2025] and len(p.prior_year_adjustments) == 1
    assert "PRIOR_YEAR" in codes(TaxAggregator(FixedFx()).run(p))


def test_duplicate_detail_levels_and_cancellations():
    p = statement(cashes=cash("D", "Dividends", 100, "US1", levelOfDetail="DETAIL") + cash("D", "Dividends", 100, "US1", levelOfDetail="SUMMARY"))
    assert len(p.dividends) == 1
    bought = trade("STK", "A", "US1", "20250102", 10, 100, "O")
    cancel = trade("STK", "A", "US1", "20250102", -10, 100, "O").replace('buySell="SELL"', 'buySell="BUY (Ca.)"')
    assert len(statement(bought + cancel).stocks) == 0


def test_date_formats():
    for raw in ("20250414;145843", "2025-04-14;14:58:43", "2025-04-14, 14:58:43", "2025-04-14", "14-Apr-25"):
        p = statement(cashes=cash("D", "Dividends", 1, "US1", raw))
        assert p.dividends.iloc[0]["date"] == "20250414", raw
    try:
        statement(cashes=cash("D", "Dividends", 1, "US1", "04/03/2025"))
    except ValueError:
        return
    raise AssertionError("ambiguous dates must be refused")


# ── exchange rates ──────────────────────────────────────────────────────────

def test_rate_gap_is_not_a_holiday():
    fx = ECBRateProvider(Path(tempfile.gettempdir()) / "no_such_cache.json", offline=True)
    fx._rates = {"2025-01-02": {"USD": 1.0321}, "2025-04-17": {"USD": 1.1360}}
    assert fx.get_rate("USD", "20251215").source == "Missing FX rate fallback"
    assert fx.get_rate("USD", "20251215", 0.85).source == "IBKR fxRateToBase fallback"
    easter = fx.get_rate("USD", "20250421")
    assert easter.source == "ECB previous business day" and abs(easter.eur_rate - 1 / 1.1360) < 1e-12


def test_non_euro_account_rates():
    info = '<AccountInformation currency="USD"/><ConversionRates><ConversionRate reportDate="20250601" fromCurrency="EUR" toCurrency="USD" rate="1.25"/></ConversionRates>'
    p = statement(cashes=cash("D", "Dividends", 100, "US1", cur="USD"), more=info)
    assert p.base_currency == "USD"
    near(float(p.dividends.iloc[0]["fxRateToBase"]), 0.8)
    assert statement(cashes=cash("D", "Dividends", 100, "US1", cur="USD")).dividends.iloc[0]["fxRateToBase"] == 0.0


def test_missing_rate_is_critical():
    r = run(cashes=cash("D", "Dividends", 100, "US1", cur="TWD"))
    assert any(c["code"] == "FX_MISSING" and c["severity"] == "critical" for c in r.checks)


# ── funds ───────────────────────────────────────────────────────────────────

ETF = trade("STK", "VWCE", "IE1", "20250102", 100, 100, "O", subCategory="ETF")


def test_etf_distribution_in_898():
    r = run(ETF, cash("VWCE CASH DIVIDEND", "Dividends", 50, "IE1"))
    assert r.e1kv_fields["898"] == 50 and r.e1kv_fields["863"] == 0 and "FUND_REPORT_MISSING" in codes(r)


def test_reporting_fund():
    report = FundReport("IE1", "20250630", deemed_income_ps=2.0, creditable_wht_ps=0.2, basis_correction_ps=1.8)
    r = run(ETF + trade("STK", "VWCE", "IE1", "20250901", -100, 110, "C", subCategory="ETF"), fund_reports=[report])
    near(r.e1kv_fields["937"], 200)
    near(r.e1kv_fields["998"], 20)
    near(r.e1kv_fields["994"], 100 * (110 - 101.8))
    near(r.tax_due, (200 + 820) * 0.275 - 20)


def test_fund_report_in_dollars():
    report = FundReport("IE1", "20250630", deemed_income_ps=2.0, basis_correction_ps=2.0, currency="USD")
    r = run(ETF, fund_reports=[report], fx=FixedFx({("USD", "20250630"): 0.85}))
    near(r.e1kv_fields["937"], 170)
    near(float(r.positions.iloc[0]["avg_cost_eur"]), 101.7)


def test_earlier_fund_report_only_raises_the_cost():
    earlier = statement(ETF.replace("2025", "2024"))
    r = run(trade("STK", "VWCE", "IE1", "20250901", -100, 110, "C", subCategory="ETF"), history=[earlier],
            fund_reports=[FundReport("IE1", "20240630", deemed_income_ps=2.0, basis_correction_ps=2.0)])
    assert r.e1kv_fields["937"] == 0
    near(r.e1kv_fields["994"], 800)


def test_non_reporting_fund_flat_rate():
    r = run(ETF, fund_reports=[FundReport("IE1", non_reporting=True, first_price=100, last_price=130)])
    near(r.e1kv_fields["937"], 2700)      # 90% of 30 × 100 shares
    r = run(ETF, fund_reports=[FundReport("IE1", non_reporting=True, first_price=100, last_price=90)])
    near(r.e1kv_fields["937"], 900)       # floor: 10% of 90 × 100 shares
    assert abs(float(r.positions.iloc[0]["avg_cost_eur"]) - 109) < 1e-6


# ── tariff, exemption, option to be taxed regularly ─────────────────────────

def test_half_cents_round_up():
    r = run(ETF, fund_reports=[FundReport("IE1", "20250630", deemed_income_ps=0.37035)])
    assert r.e1kv_fields["937"] == 37.04   # 100 × 0.37035 = 37.035


def test_official_tariff_examples():
    """USP worked examples: tax on 40,000 EUR per year."""
    for year, tax in {2023: 8619.75, 2024: 7903.70, 2025: 7593.10, 2026: 7447.20}.items():
        near(income_tax(40_000, year), tax, str(year), 0.001)
    for brackets in TARIFF.values():
        assert [b for b, _ in brackets] == sorted(b for b, _ in brackets) and [r for _, r in brackets] == sorted(r for _, r in brackets)


def test_exemption_of_22_euro():
    assert run(cashes=cash("D", "Dividends", 22, "US1")).tax_due == 0
    near(run(cashes=cash("D", "Dividends", 22.01, "US1")).tax_due, 6.05)


def test_wage_earner_allowance():
    def tax(gain: float, employee: bool = True) -> float:
        return run(trade("OPT", "O1", "", "20250401", 1, 0, "C", fifo=gain),
                   engine={"profile": TaxProfile(other_income=50_000, employee=employee)}).tariff_tax
    assert tax(730) == 0
    near(tax(1000), (1000 - 460) * 0.40)   # allowance 730 − 270
    near(tax(1460), 584)
    near(tax(1000, employee=False), 400)


def test_regular_taxation_comparison():
    r = run(cashes=cash("D", "Dividends", 1000, "GB1"), engine={"profile": TaxProfile(other_income=15_000)})
    near(r.regular_option["regular_tax"], 200)
    assert r.regular_option["recommended"] and abs(r.regular_option["saving"] - 75) < 0.01
    assert not run(cashes=cash("D", "Dividends", 1000, "GB1"), engine={"profile": TaxProfile(other_income=60_000)}).regular_option["recommended"]


# ── simulator ───────────────────────────────────────────────────────────────

RICH = TaxProfile(other_income=50_000, employee=False)


def test_simulator_basics():
    s = simulate_e1kv({"994": 1000, "892": 400, "861": 100, "857": 500}, RICH, 2025)
    near(s["tax_275"], 165); near(s["tax_25"], 25); near(s["tariff_tax"], 200); near(s["balance"], 390)
    assert s["assessed"] == 390


def test_simulator_loss_never_touches_bank_interest_or_tariff():
    s = simulate_e1kv({"892": 5000, "861": 100, "857": 500}, RICH, 2025)
    near(s["balance"], 225); near(s["losses_unused"], 5000)


def test_simulator_credit_follows_losses():
    near(simulate_e1kv({"863": 1000, "892": 900, "998": 150}, RICH, 2025)["balance"], 12.5)


def test_simulator_refunds_withheld_kest():
    s = simulate_e1kv({"862": 1000, "892": 1000, "899": 275}, RICH, 2025)
    near(s["balance"], -275)
    assert s["assessed"] == -275


def test_simulator_rejects_unknown_fields():
    try:
        simulate_e1kv({"409": 1}, RICH, 2025)
    except ValueError:
        return
    raise AssertionError("KZ 409 does not exist")


def test_form_layout_matches_the_official_pdf():
    kzs = [str(r[c]) for s in E1KV_FORM for r in s["rows"] for c in ("kest", "none") if c in r]
    official = {"856", "857", "929", "940", "860", "861", "858", "859", "934", "935", "862", "863", "981", "994", "864", "865", "891", "892",
                "982", "995", "893", "894", "895", "896", "897", "898", "936", "937", "171", "172", "173", "174", "175", "176",
                "899", "942", "984", "998", "900", "901"}
    assert len(kzs) == len(set(kzs)) and set(kzs) == official


# ── planner ─────────────────────────────────────────────────────────────────

def test_planned_sale_equals_real_sale():
    gain = trade("STK", "G", "US1", "20250102", 10, 100, "O") + trade("STK", "G", "US1", "20250201", -10, 200, "C")
    held = trade("STK", "H", "US2", "20250103", 10, 100, "O")
    mark = '<OpenPositions><OpenPosition currency="EUR" fxRateToBase="1" assetCategory="STK" symbol="H" isin="US2" reportDate="20251230" position="10" markPrice="40"/></OpenPositions>'
    base = run(gain + held, more=mark)
    row = base.positions[base.positions["symbol"] == "H"].iloc[0]
    near(row["unrealized_eur"], -600); near(row["tax_effect_eur"], -165)
    planned = run(gain + held, more=mark, hypothetical_sales=[{"symbol": "H", "isin": "US2", "quantity": 10, "price_eur": 40}])
    near(planned.tax_due - base.tax_due, -165)
    assert "POSITION_MISMATCH" not in codes(base)


# ── foreign cash ────────────────────────────────────────────────────────────

def to_usd(day: str, eur: float, usd: float) -> str:
    return trade("CASH", "EUR.USD", "", day, -eur, usd / eur, cur="USD")


def to_eur(day: str, usd: float, eur: float) -> str:
    return trade("CASH", "EUR.USD", "", day, eur, usd / eur, cur="USD")


def cash_report(**balances: tuple[float, float]) -> str:
    rows = "".join(f'<CashReportCurrency currency="{c}" fromDate="20250101" startingCash="{a}" endingCash="{b}"/>'
                   for c, (a, b) in balances.items())
    return f'<CashReport><CashReportCurrency currency="BASE_SUMMARY" startingCash="1" endingCash="1"/>{rows}</CashReport>'


def test_currency_conversion_official_example():
    # EStR Rz 6201 example 2: 7,000 dollars bought for 5,000 euro, converted back for 5,500.
    r = run(to_usd("20250110", 5000, 7000) + to_eur("20250610", 7000, 5500), more=cash_report(USD=(0, 0)))
    near(r.e1kv_fields["865"], 500); near(r.tax_due, 125)
    assert len(r.manual_processing) == 0 and not {"FX_CASH_MISMATCH", "FX_LOAN", "MANUAL_ROWS"} & codes(r)


def test_currency_spent_on_shares_official_example():
    # EStR Rz 6201b example 4: the dollars are worth 5,500 when spent, the sale brings 6,500.
    fx = FixedFx({("USD", "20250310"): 5500 / 7000, ("USD", "20250610"): 6500 / 7500})
    r = run(to_usd("20250110", 5000, 7000) + trade("STK", "B", "US1", "20250310", 100, 70, "O", cur="USD")
            + trade("STK", "B", "US1", "20250610", -100, 75, "C", cur="USD"), fx=fx, more=cash_report(USD=(0, 7500)))
    near(r.e1kv_fields["865"], 500); near(r.e1kv_fields["994"], 1000)
    near(r.tax_due, 500 * 0.25 + 1000 * 0.275)
    account = r.currency_accounts.iloc[0]
    near(account["balance"], 7500); near(account["avg_cost_eur"], 6500 / 7500, tol=1e-6)


def test_currency_average_and_partial_use():
    # 1,000 at 1.00 and 1,000 at 0.80 average 0.90; 500 of them converted at 0.96 gain 30.
    r = run(to_usd("20250110", 1000, 1000) + to_usd("20250210", 800, 1000) + to_eur("20250310", 500, 480))
    near(r.e1kv_fields["865"], 30)
    near(r.currency_accounts.iloc[0]["avg_cost_eur"], 0.9, tol=1e-6)


def test_dividend_reaches_the_account_net_of_tax():
    # Booked as +100 and -15 on one day; the 15 never arrived and must not count as spent dollars.
    dividend = cash("D", "Dividends", 100, "US1", cur="USD") + cash("D - US TAX", "Withholding Tax", -15, "US1", cur="USD")
    r = run(to_usd("20250110", 1000, 1000), dividend, fx=FixedFx({"USD": 0.9}))
    near(r.e1kv_fields["865"], 0); near(r.e1kv_fields["892"], 0)
    near(r.currency_accounts.iloc[0]["avg_cost_eur"], (1000 + 85 * 0.9) / 1085, tol=1e-6)


def test_currency_loss_offsets_securities_but_not_interest():
    loss = to_usd("20250110", 1000, 1000) + to_eur("20250610", 1000, 700)
    r = run(loss, cash("D", "Dividends", 1000, "GB1") + cash("CREDIT INT", "Broker Interest Received", 400))
    near(r.e1kv_fields["892"], 300); near(r.tax_due, 700 * 0.275 + 400 * 0.25)
    r = run(loss, cash("CREDIT INT", "Broker Interest Received", 400))
    near(r.tax_due, 100); near(r.unused_loss, 300)


def test_share_loss_order_with_currency_gains():
    # E1kv note 19: 27.5% income first, foreign tax credits last. Loss 1,000.
    gain = to_usd("20250110", 1000, 1000) + to_eur("20250610", 1000, 2000)
    r = run(LOSS_1000 + gain, cash("D", "Dividends", 300, "GB1"))
    near(r.tax_due, (1000 - 700) * 0.25)
    credited = cash("D", "Dividends", 1000, "US1") + cash("D - US TAX", "Withholding Tax", -150, "US1")
    r = run(LOSS_1000 + gain, credited)
    near(r.tax_due, 1000 * 0.275 - 150); near(r.wht_lost_to_offset, 0)


def test_margin_loan_is_not_taxed():
    # Ro 2016/15/0026: shares on credit at 1.00, loan repaid at 0.80. The 200 are no capital income.
    fx = FixedFx({("USD", "20250110"): 1.0, ("USD", "20250610"): 0.8})
    trades = trade("STK", "B", "US1", "20250110", 10, 100, "O", cur="USD") + to_usd("20250610", 800, 1000)
    r = run(trades, fx=fx, more=cash_report(USD=(0, 0)))
    near(r.e1kv_fields["865"], 0); near(r.e1kv_fields["892"], 0)
    assert "FX_LOAN" in codes(r) and "FX_CASH_MISMATCH" not in codes(r)
    assert "FX_OPENING_UNKNOWN" in codes(run(trades, fx=fx))


def test_switch_between_floating_currencies_moves_the_cost():
    # Rz 6201: dollars to francs is no exchange. The 1,000 euro stay the cost of the 900 francs.
    fx = FixedFx({"USD": 1.2, "CHF": 1.3, "DKK": 0.13})
    swap = to_usd("20250110", 1000, 1000) + trade("CASH", "USD.CHF", "", "20250210", -1000, 0.9, cur="CHF")
    r = run(swap, fx=fx)
    near(r.e1kv_fields["865"], 0)
    near(r.currency_accounts.set_index("currency").loc["CHF", "avg_cost_eur"], 1000 / 900, tol=1e-6)
    r = run(swap + trade("CASH", "EUR.CHF", "", "20250310", 950, 900 / 950, cur="CHF"), fx=fx)
    near(r.e1kv_fields["892"], 50)
    # The krone is tied to the euro, so this one is taxable: 1,000 dollars worth 1,200 euro.
    r = run(to_usd("20250110", 1000, 1000) + trade("CASH", "USD.DKK", "", "20250210", -1000, 9, cur="DKK"), fx=fx)
    near(r.e1kv_fields["865"], 200)


def test_opening_cash_balance():
    convert = to_eur("20250610", 1000, 950)
    fx = FixedFx({("USD", "20250101"): 0.9})
    report = cash_report(USD=(1000, 0))
    r = run(convert, fx=fx, more=report)
    near(r.e1kv_fields["865"], 50, "rate at the start of the statement")
    assert "FX_OPENING" in codes(r)
    r = run(convert, fx=fx, more=report, opening_positions={"CASH:USD": OpeningPosition(0, 0.8)})
    near(r.e1kv_fields["865"], 150, "rate entered by hand")
    assert "FX_OPENING" not in codes(r)
    earlier = statement(to_usd("20240610", 700, 1000))
    r = run(convert, fx=fx, more=report, history=[earlier])
    near(r.e1kv_fields["865"], 250, "earlier statement")
    assert "FX_CASH_MISMATCH" in codes(run(convert, fx=fx, more=cash_report(USD=(1000, 400))))
    assert "FX_MISSING" in codes(run(convert, more=report)) and "FX_MISSING" not in codes(r)


def test_currency_transfers_are_not_taxed():
    fx = FixedFx({("USD", "20250301"): 0.7, ("USD", "20250401"): 0.9})
    r = run(to_usd("20250110", 1000, 1000), cash("OUT", "Deposits/Withdrawals", -400, day="20250301", cur="USD"), fx=fx)
    near(r.e1kv_fields["892"], 0); near(r.currency_accounts.iloc[0]["balance"], 600)
    assert "FX_WITHDRAWAL" in codes(r)
    r = run(to_eur("20250610", 500, 500), cash("IN", "Deposits/Withdrawals", 500, day="20250401", cur="USD"), fx=fx)
    near(r.e1kv_fields["865"], 50)
    assert "FX_DEPOSIT" in codes(r)


def test_cash_movements_of_trades():
    parsed = statement(
        trade("STK", "A", "US1", "20250110", 10, 100, "O", cur="USD", comm=-1, taxes=-2)
        + trade("STK", "B", "US2", "20250111", 10, 100, "O", cur="USD", comm=-3, ibCommissionCurrency="EUR")
        + trade("FUT", "ES", "", "20250112", 1, 5000, "O", cur="USD", comm=-2, mult=50)
        + trade("STK", "C", "DE1", "20250113", 10, 100, "O"))
    assert [(m["kind"], round(m["amount"], 2)) for m in parsed.cash_movements.to_dict("records")] == [
        ("trade", -1003), ("trade", -1000), ("trade", -2)]


def test_random_currency_years_against_independent_reference():
    """300 random years. The reference keeps total cost instead of an average, in exact fractions."""
    rng = random.Random(865)
    for case in range(300):
        legs, fx, usd, cost, debt = "", {}, Fraction(0), Fraction(0), Fraction(0)
        gains = losses = Fraction(0)
        for step in range(rng.randint(2, 16)):
            day = f"2025{step // 2 + 1:02d}{step % 2 * 10 + 10}"
            amount, rate = rng.randint(1, 9) * 100, Fraction(rng.randint(70, 130), 100)
            fx["USD", day] = float(rate)
            action = rng.choice(["buy", "sell", "shares", "shares sold"])
            if action in {"buy", "shares sold"}:
                legs += to_usd(day, float(amount * rate), amount) if action == "buy" else \
                    trade("STK", f"S{step}", f"S{step}", day, -1, amount, "O", cur="USD")
                repaid = min(debt, amount)
                debt -= repaid; usd += amount - repaid; cost += (amount - repaid) * rate
            else:
                legs += to_eur(day, amount, float(amount * rate)) if action == "sell" else \
                    trade("STK", f"S{step}", f"S{step}", day, 1, amount, "O", cur="USD")
                owned = min(usd, amount)
                part = cost * owned / usd if usd else Fraction(0)
                pnl = owned * rate - part
                gains, losses = gains + max(pnl, 0), losses + min(pnl, 0)
                usd -= owned; cost -= part; debt += amount - owned
        dividends = [(rng.randint(0, 900), w) for w in (0.0, 0.15)]
        interest = rng.randint(0, 200)
        cashes = "".join(cash("D", "Dividends", g, f"{c}9") + (cash(f"D - {c} TAX", "Withholding Tax", -g * w, f"{c}9") if w else "")
                         for (g, w), c in zip(dividends, ("GB", "US")) if g)
        cashes += cash("CREDIT INT", "Broker Interest Received", interest) if interest else ""
        r = run(legs, cashes, fx=FixedFx(fx), more=cash_report(USD=(0, float(usd - debt))))

        left, tax, total = float(-losses), interest * 0.25, float(interest)
        for income, net_rate in ((dividends[0][0], 0.275), (float(gains), 0.25), (dividends[1][0], 0.125)):
            eaten = min(left, income); left -= eaten
            tax += (income - eaten) * net_rate; total += income - eaten
        near(r.e1kv_fields["865"], float(gains), f"case {case} KZ 865")
        near(r.e1kv_fields["892"], float(-losses), f"case {case} KZ 892")
        near(r.tax_due, 0.0 if total <= 22 else tax, f"case {case} tax", 0.011)
        assert "FX_CASH_MISMATCH" not in codes(r), f"case {case} balance"
        if not r.tax_timeline.empty:
            near(float(r.tax_timeline.iloc[-1]["tax_pot"]), r.tax_due, f"case {case} pot")
        if not r.below_threshold:
            near(simulate_e1kv(r.e1kv_fields, RICH, 2025)["balance"], r.tax_due, f"case {case} filed form", 0.03)


# ── properties ──────────────────────────────────────────────────────────────

def test_random_statements_against_independent_reference():
    """300 random years: moving average, offset and credit recomputed by a plain second implementation."""
    rng = random.Random(27)
    for case in range(300):
        legs, cashes, held, gains, losses = "", "", {}, 0.0, 0.0
        for step in range(rng.randint(2, 14)):
            isin = f"DE{rng.randint(1, 3)}"
            qty, cost = held.get(isin, (0, 0.0))
            price = rng.randint(50, 150)
            day = f"2025{step // 2 + 1:02d}{step % 2 * 10 + 10}"
            if qty and rng.random() < 0.5:
                sold = rng.randint(1, qty)
                pnl = sold * price - cost * sold / qty
                gains, losses = gains + max(0, pnl), losses + min(0, pnl)
                held[isin] = (qty - sold, cost * (qty - sold) / qty)
                legs += trade("STK", isin, isin, day, -sold, price, "C")
            else:
                bought = rng.randint(1, 20)
                held[isin] = (qty + bought, cost + bought * price)
                legs += trade("STK", isin, isin, day, bought, price, "O")
        pools = []
        for country, cap in (("US", 0.15), ("FI", 0.10), ("GB", 0.15)):
            gross, wht = rng.randint(0, 900), 0
            if gross:
                wht = round(gross * rng.choice([0, 0.1, 0.15, 0.35]), 2)
                cashes += cash("D", "Dividends", gross, f"{country}9") + (cash(f"D - {country} TAX", "Withholding Tax", -wht, f"{country}9") if wht else "")
                pools.append([gross, min(wht, gross * cap)])
        interest = rng.randint(0, 200)
        if interest:
            cashes += cash("CREDIT INT", "Broker Interest Received", interest)
        r = run(legs, cashes)

        loss_left = max(0.0, -losses - gains)
        credit = 0.0
        for gross, paid in sorted(pools, key=lambda p: p[1] / p[0]):
            eaten = min(loss_left, gross); loss_left -= eaten
            credit += paid * (gross - eaten) / gross
        taxable = max(0.0, gains + losses + sum(p[0] for p in pools))
        expected = 0.0 if taxable + interest <= 22 else taxable * 0.275 - credit + interest * 0.25
        near(r.tax_due, expected, f"case {case}", 0.011)
        near(r.e1kv_fields["994"], gains, f"case {case} KZ 994")
        if not r.tax_timeline.empty:
            near(float(r.tax_timeline.iloc[-1]["tax_pot"]), r.tax_due, f"case {case} pot")
        if not r.below_threshold:
            fields = {k: abs(v) for k, v in r.e1kv_fields.items()}
            simulated = simulate_e1kv({**fields, "998": sum(p[1] for p in pools)}, RICH, 2025, credit_income=sum(p[0] for p in pools if p[1]))
            if len({round(p[1] / p[0], 4) for p in pools if p[1]}) <= 1:
                near(simulated["balance"], r.tax_due, f"case {case} simulator", 0.03)
            # "Fill from my statement": the Kennzahlen as filed must reproduce the engine's tax.
            near(simulate_e1kv(fields, RICH, 2025)["balance"], r.tax_due, f"case {case} filed form", 0.03)


def test_demo_statement_is_consistent():
    r = TaxAggregator(FixedFx({"USD": 0.9, "CHF": 1.06}), profile=TaxProfile(other_income=45_000)).run(PARSE("sample_flex.xml"))
    ko = r.positions[r.positions["symbol"] == "KO"].iloc[0]
    near(ko["avg_cost_eur"], (7000 - 180) * 0.9 / 100, "assigned put lowers KO's cost", 0.001)
    assert r.e1kv_fields["901"] == 0 and r.e1kv_fields["861"] == 18.4
    near(r.total_due, r.tax_due + r.tariff_tax)


if __name__ == "__main__":
    tests = [(n, f) for n, f in inspect.getmembers(sys.modules[__name__], inspect.isfunction) if n.startswith("test_")]
    failed = 0
    for name, test in tests:
        try:
            test()
        except Exception as exc:  # noqa: BLE001 — report every failure in one run
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    print(f"accuracy test: {len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
