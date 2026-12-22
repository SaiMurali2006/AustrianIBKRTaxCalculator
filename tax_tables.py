"""Statutory tables — tariff brackets per year and treaty withholding ceilings. Data only, no logic beyond lookup."""

from __future__ import annotations

# §33 Abs. 1 EStG 1988, inflation-adjusted yearly. (upper bound EUR, marginal rate).
# 2023–2026: USP "Tarifstufen" (official worked examples are golden tests in accuracy_test.py).
# 2027: Inflationsanpassungsverordnung 2027, BGBl. II Nr. 260/2026.
_TOP = 1_000_000.0
_INF = float("inf")
TARIFF: dict[int, tuple[tuple[float, float], ...]] = {
    2023: ((11_693, 0.0), (19_134, 0.20), (32_075, 0.30), (62_080, 0.41), (93_120, 0.48), (_TOP, 0.50), (_INF, 0.55)),
    2024: ((12_816, 0.0), (20_818, 0.20), (34_513, 0.30), (66_612, 0.40), (99_266, 0.48), (_TOP, 0.50), (_INF, 0.55)),
    2025: ((13_308, 0.0), (21_617, 0.20), (35_836, 0.30), (69_166, 0.40), (103_072, 0.48), (_TOP, 0.50), (_INF, 0.55)),
    2026: ((13_539, 0.0), (21_992, 0.20), (36_458, 0.30), (70_365, 0.40), (104_859, 0.48), (_TOP, 0.50), (_INF, 0.55)),
    2027: ((13_846, 0.0), (22_491, 0.20), (37_285, 0.30), (71_960, 0.40), (107_236, 0.48), (_TOP, 0.50), (_INF, 0.55)),
}

FREIGRENZE_CAPITAL = 22.0        # §39 Abs. 1 EStG — capital income up to this stays untaxed
VERANLAGUNGSFREIBETRAG = 730.0   # §39 Abs. 5 EStG — wage earners, not for §27a Abs. 1 income

# Outer bound where no treaty figure is on file.
DEFAULT_TREATY_CAP = 0.15

# Portfolio-dividend ceiling of Austria's treaty with the source country (PwC Worldwide Tax
# Summaries, Austria, reviewed 23 July 2026). GB: the 10% rate has a 15% exception for property
# funds, which are the only UK payers that actually withhold, so 15% is the operative figure.
DBA_DIVIDEND: dict[str, float] = {
    "AE": 0.10, "AL": 0.15, "AM": 0.15, "AU": 0.15, "AZ": 0.15, "BA": 0.10, "BB": 0.15, "BE": 0.15,
    "BG": 0.05, "BH": 0.0, "BR": 0.15, "BY": 0.15, "BZ": 0.15, "CA": 0.15, "CH": 0.15, "CL": 0.15,
    "CN": 0.10, "CU": 0.15, "CY": 0.10, "CZ": 0.10, "DE": 0.15, "DK": 0.15, "DZ": 0.15, "EE": 0.15,
    "EG": 0.10, "ES": 0.15, "FI": 0.10, "FR": 0.15, "GB": 0.15, "GE": 0.10, "GR": 0.15, "HK": 0.10,
    "HR": 0.15, "HU": 0.10, "ID": 0.15, "IE": 0.10, "IL": 0.10, "IN": 0.10, "IR": 0.10, "IS": 0.15,
    "IT": 0.15, "JP": 0.10, "KG": 0.15, "KR": 0.15, "KW": 0.10, "KZ": 0.15, "LI": 0.15, "LT": 0.15,
    "LU": 0.15, "LV": 0.10, "MA": 0.10, "MD": 0.15, "ME": 0.10, "MK": 0.15, "MN": 0.10, "MT": 0.15,
    "MX": 0.10, "MY": 0.10, "NL": 0.15, "NO": 0.15, "NP": 0.15, "NZ": 0.15, "PH": 0.25, "PK": 0.15,
    "PL": 0.15, "PT": 0.15, "QA": 0.0, "RO": 0.05, "RS": 0.15, "SA": 0.05, "SE": 0.10, "SG": 0.10,
    "SI": 0.15, "SK": 0.10, "SM": 0.15, "TH": 0.23, "TJ": 0.10, "TM": 0.15, "TN": 0.20, "TR": 0.15,
    "TW": 0.10, "UA": 0.15, "US": 0.15, "UZ": 0.15, "VE": 0.15, "VN": 0.15, "XK": 0.15, "ZA": 0.15,
}

# Interest: only countries with a checked source. IE — IBKR "Information on Irish interest
# withholding" lists Austria at 0%. DE — treaty reserves interest to the residence state (WKO).
DBA_INTEREST: dict[str, float] = {"IE": 0.0, "DE": 0.0}

# Currencies tied to the euro. Converting into one of these is a taxable exchange, a switch between
# two floating currencies is not (EStR Rz 6201).
EURO_PEGGED = {"DKK", "BGN"}


def tariff_year(year: int | None) -> int:
    """Nearest year with a published tariff."""
    known = sorted(TARIFF)
    if year is None:
        return known[-2]
    return min(known, key=lambda y: (abs(y - year), y))


def income_tax(income: float, year: int | None) -> float:
    """Progressive income tax before Absetzbeträge (§33 Abs. 1 EStG)."""
    tax = 0.0
    lower = 0.0
    for upper, rate in TARIFF[tariff_year(year)]:
        if income <= lower:
            break
        tax += (min(income, upper) - lower) * rate
        lower = upper
    return tax


def marginal_rate(income: float, year: int | None) -> float:
    for upper, rate in TARIFF[tariff_year(year)]:
        if income < upper:
            return rate
    return TARIFF[tariff_year(year)][-1][1]


def treaty_cap(kind: str, country: str) -> float:
    """kind: 'dividend' or 'interest'. Unknown country → 15% outer bound."""
    table = DBA_INTEREST if kind == "interest" else DBA_DIVIDEND
    return table.get((country or "").upper(), DEFAULT_TREATY_CAP)
