"""Shared data contracts — canonical input/output types for all broker parsers and the tax engine."""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd


TRADE_COLUMNS = [
    "date",
    "datetime",
    "currency",
    "fxRateToBase",         # source currency → EUR. Parsers of non-EUR accounts must convert or leave 0.0.
    "assetCategory",
    "symbol",
    "description",
    "isin",
    "quantity",
    "tradePrice",
    "proceeds",
    "ibCommission",
    "openCloseIndicator",
    "cost",
    "fifoPnlRealized",
    "buySell",
    "settleDate",
    "isFund",               # True for ETFs/funds, however the broker labels them
    "closeReason",          # "" | "ASSIGNED" | "EXERCISED" | "EXPIRED"
    "underlying",
    "putCall",              # "P" | "C" | ""
    "strike",
]

CASH_COLUMNS = [
    "date",
    "datetime",
    "currency",
    "fxRateToBase",
    "symbol",
    "description",
    "isin",
    "amount",
    "type",
    "tax",
    "kind",                 # "income" | "wht" | "expense" | "" (engine then infers from type/text)
    "sourceCountry",        # ISO-2 country that withheld, when the statement names it
    "isFund",
    "reportDate",
]

# Every booking that changes a foreign cash balance. `kind`: "trade" | "income" (dividends and
# interest, net of the tax withheld) | "expense" | "transfer" (deposit or withdrawal) |
# "conversion" (`currency`/`amount` is what was sold, `counterCurrency`/`counterAmount` what came in).
CASH_MOVEMENT_COLUMNS = [
    "date", "datetime", "currency", "fxRateToBase", "amount", "kind",
    "counterCurrency", "counterAmount", "payer", "symbol",
]

CASH_BALANCE_COLUMNS = ["currency", "starting", "ending", "fromDate"]

OPEN_POSITION_COLUMNS = ["symbol", "isin", "assetCategory", "quantity", "markPrice", "currency", "fxRateToBase", "date"]


@dataclass
class ParsedData:
    """Broker-agnostic statement data after parsing. All broker parsers must produce this."""

    stocks: pd.DataFrame
    options: pd.DataFrame
    dividends: pd.DataFrame
    bond_interest: pd.DataFrame
    bank_interest: pd.DataFrame
    funds: pd.DataFrame
    cash_other: pd.DataFrame
    all_trades: pd.DataFrame
    all_cash: pd.DataFrame
    corporate_actions: pd.DataFrame = field(default_factory=pd.DataFrame)
    pil_payments: pd.DataFrame = field(default_factory=pd.DataFrame)
    expenses: pd.DataFrame = field(default_factory=pd.DataFrame)
    prior_year_adjustments: pd.DataFrame = field(default_factory=pd.DataFrame)
    open_positions: pd.DataFrame = field(default_factory=pd.DataFrame)
    cash_movements: pd.DataFrame = field(default_factory=pd.DataFrame)
    cash_balances: pd.DataFrame = field(default_factory=pd.DataFrame)
    base_currency: str = "EUR"
    fund_flag_available: bool = True
    notes: list[dict[str, str]] = field(default_factory=list)


@dataclass
class TaxProfile:
    """What the engine must know about the person to price tariff income (KZ 857)."""

    other_income: float | None = None   # taxable income without capital income; None = not given
    employee: bool = True               # wage earner → §39 Abs. 5 Veranlagungsfreibetrag
    other_nonwage: float = 0.0          # further non-wage income already part of the assessment


@dataclass
class OpeningPosition:
    """Holding at the start of the first supplied statement. Foreign cash uses the key
    `CASH:USD` and the average cost in EUR per unit of that currency."""

    quantity: float
    avg_cost_eur: float


@dataclass
class FundReport:
    """Per-share OeKB figures of a reporting fund, or redemption prices of a non-reporting one."""

    isin: str
    date: str = ""                        # YYYYMMDD; non-reporting funds always use 31 December
    deemed_income_ps: float = 0.0         # fund currency per share, KZ 937
    distribution_ps: float = 0.0          # fund currency per share, KZ 898; >0 replaces the cash booking
    creditable_wht_ps: float = 0.0        # fund currency per share, KZ 998
    basis_correction_ps: float = 0.0      # fund currency per share, signed
    non_reporting: bool = False
    first_price: float = 0.0
    last_price: float = 0.0
    currency: str = "EUR"


@dataclass
class SplitAdjustment:
    """User-confirmed split: `ratio` new shares for one old share."""

    isin: str
    date: str
    ratio: float


@dataclass
class TaxResult:
    e1kv_fields: dict[str, float]
    category_totals: dict[str, float]
    audit: pd.DataFrame
    manual_processing: pd.DataFrame
    tax_due: float
    foreign_tax_credit: float
    taxable_27: float = 0.0
    taxable_25: float = 0.0
    stock_gain_total: float = 0.0
    stock_loss_total: float = 0.0
    deriv_gain_total: float = 0.0
    deriv_loss_total: float = 0.0
    dividend_total: float = 0.0
    bond_interest_total: float = 0.0
    bank_interest_total: float = 0.0
    excess_wht: float = 0.0
    foreign_tax_credit_27: float = 0.0
    foreign_tax_credit_25: float = 0.0
    excluded_isins: list[str] = field(default_factory=list)
    tax_year: int | None = None
    pil_payments: pd.DataFrame = field(default_factory=pd.DataFrame)
    corporate_actions: pd.DataFrame = field(default_factory=pd.DataFrame)
    tax_timeline: pd.DataFrame = field(default_factory=pd.DataFrame)
    fund_distribution_total: float = 0.0
    fund_deemed_total: float = 0.0
    currency_gain_total: float = 0.0
    currency_loss_total: float = 0.0
    currency_accounts: pd.DataFrame = field(default_factory=pd.DataFrame)
    tariff_income: float = 0.0
    tariff_tax: float | None = None
    total_due: float = 0.0
    wht_above_cap: float = 0.0
    wht_lost_to_offset: float = 0.0
    non_deductible_total: float = 0.0
    unused_loss: float = 0.0
    below_threshold: bool = False
    regular_option: dict[str, float | bool] | None = None
    checks: list[dict[str, str]] = field(default_factory=list)
    positions: pd.DataFrame = field(default_factory=pd.DataFrame)
    missing_basis: list[dict[str, object]] = field(default_factory=list)
    prior_year_adjustments: pd.DataFrame = field(default_factory=pd.DataFrame)

    @property
    def taxable_base(self) -> float:
        return round(self.taxable_27 + self.taxable_25, 2)
