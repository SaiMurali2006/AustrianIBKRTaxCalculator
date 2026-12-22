# CLAUDE.md — Austrian KESt Tax Engine

## Project Purpose

Web dashboard that ingests brokerage statement data, calculates Austrian tax on capital income (27.5% securities pot, 25% bank-interest pot, personal tariff for options), and maps results to E1kv form Kennzahlen using the codes from the official BMF E1kv 2025 form (version 27.06.2025). Supports IBKR Flex Query XML today; adding a new broker requires only one new file and two lines in the registry.

The UI is a **React + TypeScript** app (Apex Design Language — see `Design.md`) talking to a thin **FastAPI** backend that wraps the frozen Python tax engine. The legacy Streamlit UI (`app.py` + `styles.py`) was retired in this migration.

---

## Architecture

```
Broker Statement (any format)
        ↓
  parsers/<broker>.py   parse(source) → ParsedData
        ↓
  models.ParsedData     canonical data contract
        ↓
  tax_engine.TaxAggregator
        ├── DerivativeProcessor     options / FOP, FIFO legs, premium transfer into shares
        ├── CapitalGainsProcessor   stocks/ETFs per ISIN, moving average, splits, fund reports
        ├── CurrencyProcessor       foreign cash per currency, moving average, loans tracked untaxed
        ├── _cash_rows              dividends, bond interest, bank interest, withholding, fees
        ├── _Ledger + _compute_tax  the ONLY place the tax is computed
        └── _checks                 everything that blocks filing
        (simulate_e1kv + E1KV_FORM: tax on a form filled in by hand)
        ↓
  models.TaxResult
        ↓
  backend/ (FastAPI)   serializes ParsedData/TaxResult → JSON (NO tax logic)
        ↓
  frontend/ (React + TS + plain CSS)   Apex Design Language UI
```

The canonical boundary is `models.ParsedData`. Any broker parser must produce this object. The tax engine and UI must never import broker-specific code.

### Two-tier split (since the Apex UI migration)

The Python side (`models.py`, `parsers/`, `tax_engine.py`, `tax_tables.py`, `currency_provider.py`) is the **engine library** — the single source of truth for all tax/E1kv logic. `backend/` is a thin FastAPI layer that only parses → serializes; it must add **no** tax logic (no E1kv mapping, no rate math). `frontend/` is a Vite + React + TypeScript app implementing the **Apex Design Language** (`Design.md`): `color-mix()` token theme, live light/dark/system + accent switcher, ECharts.

See **Design.md** for the binding visual contract (tokens, type/radius/motion scales, component specs). Its anti-patterns are hard rules: no hardcoded hex in a component, no `font-weight < 700` for UI text, no radius outside `{18,14,12,10,8,6}`, and **never** pass `var(--x)` strings into an ECharts canvas — resolve them with `cssVar()` (see `frontend/src/theme/chartTheme.ts`).

---

## File Responsibilities

| File | Role | May import |
|---|---|---|
| `models.py` | `ParsedData`, `TaxResult`, column constants | stdlib, pandas |
| `parsers/__init__.py` | `BROKER_REGISTRY`, `BROKER_SAMPLES`, `get_parser()` | `models`, `.ibkr_flex` |
| `parsers/ibkr_flex.py` | IBKR Flex XML → `ParsedData`; owns `SAMPLE_XML`; reads `Trade`, `CashTransaction`, `CorporateAction`, `OpenPosition`, `CashReportCurrency` nodes; splits PIL into its own bucket | `models`, stdlib, pandas |
| `tax_engine.py` | `ParsedData` → `TaxResult`; broker-agnostic; E1kv form metadata and simulator | `models`, `currency_provider`, `tax_tables` |
| `tax_tables.py` | Statutory figures only: income-tax tariff per year, exemptions, treaty withholding rates | stdlib |
| `currency_provider.py` | EUR conversion, ECB cache | stdlib only |
| `backend/main.py` | FastAPI: `/api/brokers`, `/api/parse` (statement + earlier years), `/api/calculate`, `/api/plan`, `/api/simulate`, `/api/e1kv-form`, `/api/export/{kind}`; bounded in-memory md5 two-step cache (parse keyed by content hash, calc keyed additionally by options) | `parsers`, `tax_engine`, `currency_provider`, `models`, `.serialize`, `fastapi` |
| `backend/serialize.py` | DataFrame/dataclass → JSON; `parsed_summary`, `result_to_json`, and the `performance` block (its tax figures are read off the engine's running pot). No tax logic | `models`, pandas |
| `frontend/src/theme/` | `tokens.css` (Design.md §3.2 verbatim + globals), `ThemeProvider.tsx`, `onAccent.ts`, `chartTheme.ts` | — |
| `frontend/src/components/` | Apex primitives: `AppShell` (+LogoBadge/ThemePopover/SegmentedControl), `primitives.tsx`, `Chart.tsx` (ECharts), `icons.tsx` | theme |
| `frontend/src/views/` | `Controls`, `Adjustments`, `ExecutiveSummary`, `Simulator`, `Planner`, `Funds`, `AuditTrail`, `Performance`, `TaxPot` | components, api |
| `frontend/src/api/client.ts` | typed fetch wrapper + result types | — |
| `frontend/src/api/amounts.ts` | Reads `1.234,56` and `1,234.56`; formats for FinanzOnline | — |
| `accuracy_test.py` | Golden cases worked out by hand from the cited rule, plus two sets of 300 random years against a second implementation | `parsers`, `tax_engine`, `tax_tables` |
| `smoke_test.py` | Engine verification with structural and directional value assertions | `parsers`, `tax_engine` |

> `app.py` + `styles.py` (Streamlit) were **removed** in the Apex migration. Do not recreate a Python UI; the frontend owns all rendering.

---

## Adding a New Broker

1. Create `parsers/<broker_slug>.py` (e.g., `parsers/degiro.py`).
2. Expose exactly one public function: `parse(source: str | Path | bytes) -> ParsedData`.
3. Populate all `ParsedData` fields — see `models.py` for the schema.
4. In `parsers/__init__.py`, add one entry to `BROKER_REGISTRY` and (optionally) `BROKER_SAMPLES`.

That's it. The tax engine and UI require no changes.

---

## Canonical Data Contract — `models.ParsedData`

All broker parsers must produce this dataclass. The tax engine reads only these fields.

```python
@dataclass
class ParsedData:
    stocks: pd.DataFrame         # TRADE_COLUMNS, assetCategory == STK
    options: pd.DataFrame        # TRADE_COLUMNS, assetCategory in {OPT, FOP, WAR, IOPT}
    funds: pd.DataFrame          # TRADE_COLUMNS, FUND + any unrecognised assetCategory (manual review)
    dividends: pd.DataFrame      # CASH_COLUMNS, dividend/withholding keywords (27.5% basket)
    bond_interest: pd.DataFrame  # CASH_COLUMNS, bond coupon / accrued interest (27.5% basket)
    bank_interest: pd.DataFrame  # CASH_COLUMNS, broker credit/debit interest on cash (25% basket)
    cash_other: pd.DataFrame     # CASH_COLUMNS, everything else
    all_trades: pd.DataFrame     # TRADE_COLUMNS, unfiltered
    all_cash: pd.DataFrame       # CASH_COLUMNS, unfiltered
    pil_payments: pd.DataFrame   # payments in lieu, SYEP and stock-lending income
    expenses: pd.DataFrame       # broker/ADR fees, accrued interest paid — shown, never deducted
    prior_year_adjustments: pd.DataFrame  # booked now, dated last year — left out
    corporate_actions: pd.DataFrame
    open_positions: pd.DataFrame # OPEN_POSITION_COLUMNS, for reconciliation and the planner
    cash_movements: pd.DataFrame # CASH_MOVEMENT_COLUMNS, every booking that changes a foreign balance
    cash_balances: pd.DataFrame  # CASH_BALANCE_COLUMNS, the broker's opening and closing cash per currency
    base_currency: str
    notes: list[dict]            # parser warnings, shown in the filing checks
```

Every cash row lands in **exactly one** bucket. The broker's `type` decides; the description is consulted only for withholding rows and rows without a type.

Interest is split at the parser layer because the two flows fall into different KESt baskets — bond coupons stay in the 27.5% basket, bank-deposit interest is taxed at 25% and cannot be offset against securities losses (§27a Abs. 2 EStG).

**`TRADE_COLUMNS`** (defined in `models.py`):
`date`, `datetime`, `currency`, `fxRateToBase`, `assetCategory`, `symbol`, `description`, `isin`, `quantity`, `tradePrice`, `proceeds`, `ibCommission`, `openCloseIndicator`, `cost`, `fifoPnlRealized`, `buySell`, `settleDate`, `isFund`, `closeReason` (`ASSIGNED`/`EXERCISED`/`EXPIRED`), `underlying`, `putCall`, `strike`

`fxRateToBase` always means source currency → **EUR**. A parser for a non-EUR account must convert it, or pass `0.0` so the row is flagged.

**`CASH_COLUMNS`** (defined in `models.py`):
`date`, `datetime`, `currency`, `fxRateToBase`, `symbol`, `description`, `isin`, `amount`, `type`, `tax`, `kind` (`income`/`wht`/`expense`), `sourceCountry`, `isFund`, `reportDate`

**`CASH_MOVEMENT_COLUMNS`** (defined in `models.py`):
`date`, `datetime`, `currency`, `fxRateToBase`, `amount`, `kind` (`trade`/`income`/`expense`/`transfer`/`conversion`), `counterCurrency`, `counterAmount`, `payer`, `symbol`

One row per booking, signed, commission included when it was charged in the same currency. EUR-only bookings are left out. In a `conversion` row `currency`/`amount` is what was sold and `counterCurrency`/`counterAmount` what came in. Futures and CFDs carry no `proceeds`: that figure is a contract value, not cash.

Missing optional fields should be `None` / `0.0` — never raise on missing input.

### Unknown asset categories

In `parsers/ibkr_flex.py`, any `assetCategory` that is not in `{STK, OPT, FOP, WAR, IOPT, FUND}` (e.g. `FUT`, `BOND`) is concatenated into `funds` so it surfaces in the manual review queue. Silent exclusion from the tax calculation is not acceptable. Currency pairs (`CASH`, `EUR.USD`) are the exception: they become `cash_movements`.

---

## Broker Registry

Defined in `parsers/__init__.py`:

```python
BROKER_REGISTRY: dict[str, Callable[[str | Path | bytes], ParsedData]] = {
    "IBKR Flex XML": _ibkr_parse,
    # "Degiro CSV": _degiro_parse,  ← add new brokers here
}

BROKER_SAMPLES: dict[str, str] = {
    "IBKR Flex XML": _IBKR_SAMPLE,
    # "Degiro CSV": _DEGIRO_SAMPLE,
}
```

The UI populates its broker `selectbox` directly from `BROKER_REGISTRY.keys()`. No UI code needs to change when adding a broker.

---

## Tax Engine Constants

`tax_engine.py`: `KEST_RATE = 0.275`, `KEST_RATE_BANK = 0.25`, `DBA_DIVIDEND_CAP = 0.15` (outer bound for countries without an entry). Tariff brackets, the EUR 22 exemption, the EUR 730 Veranlagungsfreibetrag and treaty rates per country live in `tax_tables.py`. **Add each new tariff year there** and check it against the official worked example in `accuracy_test.py`.

E1kv Kennzahl mapping — verified against the official **BMF E1kv 2025** form (`https://www.bmf.gv.at/`, version 27.06.2025). All values are foreign-broker (IBKR is a foreign depot from Austria's perspective).

| Kennzahl | Category | Basket | Note |
|---|---|---|---|
| `"994"` | Foreign stock / ETF / bond realized gains (*ausländische Substanzgewinne*) | 27.5% | Moving-average realization (§27 Abs. 3 EStG), form section 1.3.2. Domestic equivalent is KZ 981 — not used for foreign-broker accounts. |
| `"865"` | Currency gains on foreign cash (*Überschüsse 25%*, form note 8) | **25%** | Form section 1.3.2, inside the loss offset. Not to be confused with KZ 861. |
| `"892"` | Foreign stock/ETF/bond realized losses (*ausländische Substanzverluste*, §27 Abs 3) and currency losses | 27.5% | Form section 1.3.2. Derivative losses do NOT land here. |
| `"857"` | Non-securitised derivatives without freiwilliger Steuerabzug, gains and losses NET signed (§27a Abs. 2, form section **1.1.2**) | **General tariff** | Own pot. Never netted with the 27.5% pot in either direction (§27 Abs. 8 Z 3). Priced with `income_tax()` once the person's other income is known, otherwise `tariff_tax = None` and a critical check. Commissions are deductible. Securitised derivatives (WAR/IOPT) belong in KZ 995/896 and go to the manual queue. |
| `"863"` | Foreign dividends AND bond coupon interest (*Auslandsdividenden* + *Zinserträge aus Wertpapieren*, §27 Abs. 2, form section 1.3.1) | 27.5% | Gross income. There is **no KZ 409** on the form — bond coupons share KZ 863 with dividends. The engine keeps an internal dividend/bond split only for the per-income-type WHT cap. |
| `"898"` / `"937"` | Fund distributions / deemed distributions (§186 InvFG, form section 1.3.4) | 27.5% | ETFs only. 937 needs the OeKB figures entered as `FundReport`; without them the result carries a critical check. |
| `"861"` | Foreign bank deposit interest (§27a Abs. 1 Z 1, form section 1.2.1) | **25%** | Cannot be offset against securities losses |
| `"998"` | Creditable foreign WHT, 27.5% basket | — | Capped **per payer (ISIN) and income type** at the treaty rate of the source country, then reduced for income consumed by losses (E1kv note 22). |
| `"901"` | Creditable foreign WHT, 25% basket | — | Rare (bank-deposit WHT) |

`PRE-2011 EXEMPT` is an internal audit-only marker — rows tagged this way are excluded from every Kennzahl (see Altbestand section below).

Mutual funds (`FUND`) and any unrecognised asset categories are routed to `manual_processing`. ETFs arrive as `STK` with `isFund = True` and are calculated.

### Three pots

```python
losses     = stock_loss + currency_loss
pot_27     = stock_gain + dividends + bond_interest + fund_income − losses (first)
currency   = currency_gain − losses left over   # 25%, same loss offset (form section 1.3)
pot_25     = bank_interest + currency  # losses never reach bank interest (§27 Abs. 8 Z 1)
pot_tariff = deriv_gain + deriv_loss   # never netted with pot_27 (§27 Abs. 8 Z 3)
tax_due    = pot_27 * 0.275 - credit_27  +  pot_25 * 0.25 - credit_25
total_due  = tax_due + (income tax with pot_tariff − income tax without it)
```

No pot carries a loss into another year. Capital income of up to EUR 22 a year is untaxed (§39 Abs. 1). Order of the loss offset (E1kv note 19): 27.5% income without foreign tax, then currency gains, then income with foreign tax, so as much credit as possible survives. `_compute_tax(_Ledger)` is the single implementation; the result, the running tax pot and the planner all call it.

### Foreign withholding tax credit

Per payer: `min(max(0, net tax paid), gross × treaty rate)`. The rate comes from `tax_tables.treaty_cap(kind, country)`; the country from the broker's `- XX TAX` text, else the ISIN prefix. A net refund is never a credit. The rest is split into `wht_above_cap` (reclaim abroad) and `wht_lost_to_offset` (gone); `excess_wht` is their sum.

### Cost basis across years

`TaxAggregator.run(parsed, history=[...])` takes earlier **single-year** statements. They supply purchases and open option legs only; nothing in them enters this year's figures. Shares sold without a known purchase use the broker's cost (warning) or zero cost (critical check). `opening_positions` lets the person enter quantity and average cost by hand. `splits` applies only splits the person confirmed.

### Foreign cash (`CurrencyProcessor`)

EStR Rz 6201 to 6201c (text of 21.04.2026) and E1kv note 8. One balance per currency, moving average (the law names no method for cash).

- Converting into EUR, paying for securities, fees and interest: exchange at market value, gain KZ 865, loss KZ 892. Also when the shares are quoted in the same currency.
- Conversions use their own rate (Rz 6201c), everything else the ECB rate.
- Switching between two floating currencies is no exchange: the cost moves along. Currencies in `tax_tables.EURO_PEGGED` count as euro.
- A negative balance is a private loan. It is tracked, never taxed (VwGH 18.12.2017, Ro 2016/15/0026).
- Dividends and interest arrive net of the tax withheld on the same day.
- Deposits enter at the rate of the day (warning), withdrawals leave at their own cost.
- Opening balance: earlier statements, else `opening_positions["CASH:USD"]`, else the rate at the start of the statement (warning). The broker's Cash Report supplies the quantity and the closing balance to check against.

### Pre-2011 Grandfathering (§ 124b Z 185 EStG)

Securities acquired before **1 January 2011** (derivatives and interest-bearing instruments: **31 March 2012**) are tax-free on capital gains for private investors. IBKR statements do not carry the original acquisition date for transferred positions, so detection is impossible from XML alone.

The UI exposes a `Pre-2011 Altbestand (exempt)` multiselect, plus a per-ISIN `st.number_input` for the Altbestand quantity. The selection and quantities are passed as `TaxAggregator.run(parsed, excluded_isins=..., altbestand_quantities={isin: qty})`.

Per-pool model inside `CapitalGainsProcessor`:
- Each symbol holds two pools: `alt_qty` (frozen, tax-exempt forever) and `qty`/`avg_cost` (taxable Neubestand, moving average).
- A BUY always adds to Neubestand. A SELL depletes the Altbestand pool first; only the excess hits Neubestand and is reported on KZ 994/892.
- Altbestand-depleted rows keep `e1kv_field = "PRE-2011 EXEMPT"` and `realized_pnl_eur = 0`; an `altbestand_qty_used` audit column shows how many units came out of the exempt pool.
- If the user marks an ISIN without a quantity, the pool is treated as effectively infinite — legacy "exclude all units" behaviour.

### Fee Deductibility (`include_fees` toggle)

Austrian private account rules (**§ 20 Abs. 2 EStG**) prohibit deduction of brokerage fees for taxable capital gain purposes. The engine defaults to `include_fees=False`.

`TaxAggregator.__init__(fx_provider, include_fees=False)` — pass `include_fees=True` for business accounts or non-Austrian jurisdictions.

**Stock P/L effect:**
- `include_fees=False`: commission is never added to cost basis on BUY, and never subtracted from proceeds on SELL → taxable gain = gross price difference only.
- `include_fees=True`: commission is added to cost basis on BUY and subtracted from proceeds on SELL (previous behaviour).

**Derivatives:** the ban covers special-rate income only (§20 Abs. 2, §27a Abs. 4 Z 2), so option commissions are deducted by default (`deduct_derivative_fees=True`). When an option is exercised, its premium moves into the shares **without** the commission.

**Audit column `commission_eur` is always the actual fee** regardless of the toggle — the user can always see what the broker charged.

### Derivative P/L

- Opening and closing legs are matched FIFO per contract; each leg is converted at its own day's rate. Premium of written options is taxed when the position ends, not when it is received.
- Exercise or assignment with a matching share booking: no option income; the premium changes the cost or proceeds of the shares (EStR Rz 6176). Without a matching booking: cash settlement, with a warning.
- Closing leg without an opening leg: `fifoPnlRealized`, else the closing cash flow with a critical check.

**Never use `float_value or fallback`** for numeric P/L — `0.0` is falsy in Python and would replace a legitimate break-even result with the fallback.

---

## FX Conversion

`currency_provider.ECBRateProvider` handles all conversions. Resolution order:

1. EUR base → rate 1.0
2. ECB cache exact date match
3. Fetch from the ECB (90-day file for recent dates, full history otherwise)
4. Nearest prior business day in cache, at most 6 days back — a longer gap is missing data, not a holiday
5. IBKR `fxRateToBase` fallback
6. 1.0 with source `"Missing FX rate fallback"` — never crashes, always raises a critical check

Cache lives at `.cache/ecb_rates.json` (gitignored). Every converted value carries a `FxRate` record for the audit trail.

---

## Naming Conventions

- Functions / variables: `snake_case`
- Private helpers: leading underscore (`_load_xml`, `_normalise_trade`, `_num`)
- Classes: `PascalCase`
- DataFrame column suffixes: `_eur` for converted amounts, `_original` for source-currency
- State-tracking columns: `old_*`, `new_*` (e.g., `old_avg_cost_eur`, `new_quantity`)
- Asset categories: `UPPERCASE` strings matching IBKR codes (`STK`, `OPT`, `FUND`, …)
- E1kv Kennzahlen: string literals (`"994"`, `"865"`, `"892"`, `"981"`, `"863"`, `"861"`, `"998"`, `"901"`) — never integers

---

## Error Handling Rules

- Never raise on bad input values — use `_num()` pattern (returns `0.0` on invalid float).
- Never raise on missing FX rates — fall through the resolution chain.
- Empty DataFrames are valid input — every processor returns `(0.0, 0.0, empty_df)` gracefully.
- Network failures are non-fatal — ECB fetch wrapped in try/except; app works fully offline.
- Validate only at system boundaries (XML upload, ECB API response).
- Dates are the exception: an ambiguous format such as `04/03/2025` is refused (HTTP 422). Guessing would pick a wrong rate or year.
- Anything the engine cannot decide becomes an entry in `TaxResult.checks`, never a silent assumption.

---

## UI / Styling

> **Current UI is the React frontend** (`frontend/`), styled by the **Apex Design Language** — `Design.md` is the binding contract. There are no hardcoded category hex colors; every surface derives from the user's `--accent` via `color-mix()`, and semantic values use `--positive` / `--danger`. The views live in `frontend/src/views/`; charts are ECharts (`Chart.tsx` + `chartTheme.ts`), not Altair.
>
> **The subsections below (Streamlit/Altair specifics) are historical** — they describe the retired `app.py` + `styles.py` UI and are kept only as a record of the prior behavior the React app reached parity with. Do not implement against them.

### Three-view navigation

The sidebar radio offers three views:

| View | Function | Data source |
|---|---|---|
| Executive Summary | `render_summary(result, parsed)` | `TaxResult` + `ParsedData` |
| Detailed Audit Trail | `render_audit(result)` | `TaxResult.audit` |
| Performance | `render_performance(result)` | `TaxResult.audit` filtered to STK/OPT |

### Session State Caching

Two-step cache: parsing depends only on `(xml_payload, broker)`; calculation depends additionally on `(include_fees, excluded_isins)`. This lets the Altbestand selector recalculate without re-parsing the XML, and keeps view-switching free.

```python
parse_key = "parse_" + md5(xml_payload).hexdigest() + broker
if parse_key not in st.session_state:
    st.session_state[parse_key] = get_parser(broker)(xml_payload)
parsed = st.session_state[parse_key]

calc_key = parse_key + fee_flag + "|".join(sorted(excluded_isins))
if calc_key not in st.session_state:
    st.session_state[calc_key] = TaxAggregator(..., include_fees=include_fees) \
        .run(parsed, excluded_isins=excluded_isins)
result = st.session_state[calc_key]
```

### Performance View (Altair)

`render_performance(result)` builds three Altair charts from `result.audit` filtered to `category in {"STK", "OPT"}`:

- **Cumulative P/L timeline** — area + line + coloured scatter, interactive zoom/pan.
- **Monthly breakdown** — grouped bars: gains (green), fees (gold), estimated KeSt (red).
- **Top holdings** — horizontal bar per symbol, green/red by P/L sign.

The Altair dark theme is registered at module level in `app.py` and must match the CSS palette. Charts use `_date:T` (pandas datetime) for temporal axes — never format as a string before passing to Altair.

### Metric Card HTML Structure

All six metric cards **must** be rendered in a single `st.markdown` call. Splitting across multiple calls puts each card in its own Streamlit wrapper `<div>`, breaking the CSS grid (cards stack vertically instead of 3×2).

```python
cards_html = '<div class="metric-grid">'
for color, field, label, value, tip in field_cards:
    cards_html += f'<div class="card-wrap" data-tip="{tip}"><div class="tax-card {color}">...</div></div>'
cards_html += "</div>"
st.markdown(cards_html, unsafe_allow_html=True)
```

### Tooltip Architecture

Tooltips use a CSS `::after` pseudo-element on `.card-wrap[data-tip]`.

- Tooltip appears **above** the card (`bottom: calc(100% + 9px)`) — never covered by the status strip below.
- `.card-wrap` has `z-index: 1` by default; `:hover` raises it to `z-index: 10`. This is required because `animation` on `.card-wrap` creates a CSS stacking context — without raising the hovered card's context, siblings painted later in DOM order cover the tooltip regardless of the `::after` z-index value.
- `div[data-testid="stMarkdownContainer"]` and related Streamlit wrappers are forced to `overflow: visible` so the tooltip is never clipped.
- Tooltip text is plain — `<a href>` tags in `data-tip` render literally, not as links. For clickable source links use the `st.expander("E1kv Field References")` below the cards.
- For Streamlit-native widgets (`st.metric`, `st.selectbox`, etc.) use the built-in `help=` parameter.

### Sample Data Behaviour

The embedded sample toggle defaults to `False` — users must explicitly enable it. When active without a real file uploaded, a blue `st.info` banner is shown so the user always knows they are looking at demo data, not their own results.

---

## Code Style

- Type hints on all function signatures; `from __future__ import annotations` at top of each file.
- Dataclasses (`@dataclass`) for all data-transfer objects.
- No comments unless the *why* is non-obvious (hidden constraint, workaround, legal requirement).
- No docstrings beyond a single-line module docstring and brief class docstrings.
- No logging module in the engine — the audit trail is the paper trail; the backend surfaces errors as JSON `{detail}` at the boundary.
- Pandas for all tabular data; no custom loop-based aggregations when a vectorized op exists.

> The rules above govern the Python **engine + backend**. The React **frontend** follows the Apex Design Language (`Design.md`): TypeScript strict, token-driven CSS, no hardcoded hex, `font-weight ≥ 700` for UI text, ECharts colors resolved via `cssVar()`.

---

## Dependencies

**Python** (`requirements.txt`) — engine + backend only:

```
pandas>=2.2
fastapi>=0.110
uvicorn[standard]>=0.29
python-multipart>=0.0.9
```

The engine (`models.py`, `parsers/`, `tax_engine.py`, `currency_provider.py`) is standard library + pandas only. `streamlit` / `altair` were removed with the Streamlit UI. Do not add Python dependencies without a strong reason.

**Frontend** (`frontend/package.json`) — React 18 + TypeScript + Vite, ECharts for charts:

```
react / react-dom ^18.3      echarts ^5.5 + echarts-for-react ^3.0
vite ^5.4 + @vitejs/plugin-react      typescript ^5.6
```

No CSS framework, no CSS-in-JS — plain CSS custom properties only (Design.md §2). Do not add a UI/component library; build primitives from tokens.

---

## Running Locally

Two processes. **Backend** (FastAPI, from the repo root so the engine's absolute imports resolve):

```powershell
.\venv\Scripts\Activate.ps1
uvicorn backend.main:app --reload --port 8000
```

**Frontend** (Vite dev server; proxies `/api` → `127.0.0.1:8000`):

```powershell
npm install --prefix frontend   # first run only
npm run dev --prefix frontend   # http://localhost:5173
```

Type-check + production build: `npm run build --prefix frontend`.

Tests (engine only, no server, offline): `python smoke_test.py` and `python accuracy_test.py`. Run both after every engine change.

---

## What NOT to Do

- Do not put broker-specific parsing logic in `tax_engine.py`, `backend/`, or the frontend.
- Do not put tax calculation logic in any parser, in `backend/`, or in the frontend — the Python engine is the single source of truth; `backend/serialize.py` only reshapes what it computed.
- Do not hardcode currency conversion logic outside `currency_provider.py`.
- Do not hardcode a hex color in a frontend component, use `font-weight < 700` for UI text, or pass `var(--token)` strings into an ECharts canvas — see `Design.md` anti-patterns.
- Do not reintroduce a Python/Streamlit UI (`app.py`/`styles.py` are retired) — all rendering lives in `frontend/`.
- Do not store secrets in code — use environment variables / a gitignored `.env` (never commit).
- Do not commit `.cache/`, generated CSV reports, or `venv/`.
- Do not add E1kv field mapping outside `tax_engine.py`.
- Do not import from `parsers/ibkr_flex.py` directly — always go through `parsers.get_parser()`.
- Do not use Python `or` for numeric fallback logic (`0.0 or fallback` silently replaces legitimate zero values — use an explicit `if value != 0.0` check instead).
- Do not silently discard trades with unrecognised `assetCategory` — route them to the manual queue.
- Do not include `DIV`/`INT` audit rows in trading performance calculations — filter to `STK`/`OPT` only.
- Do not hardcode commissions into the taxable gain calculation — always route through the `include_fees` flag on `TaxAggregator` / the processors. Default must be `False` (Austrian § 20 Abs. 2 EStG). Option commissions are the exception: they are deductible.
- Do not lump bank-deposit interest into the 27.5% basket. Bank interest is taxed at 25% (§27a Abs. 2 EStG) and cannot be offset against securities losses. The parser must classify "Credit Interest" / "Debit Interest" / "Broker Interest" into `ParsedData.bank_interest`, separate from `bond_interest`.
- Do not net gains against losses before emitting Kennzahlen. KZ 994 (gains) and KZ 892 (losses) must be reported separately so the Finanzamt can verify Verlustausgleich.
- Do not silently discard non-creditable foreign WHT. Surface it via `TaxResult.excess_wht` so the user can reclaim from the source country.
- Do not route non-securitised derivative gains to KZ 981. KZ 981 is for *inländische* (domestic) substance gains only. Foreign-broker option/futures gains belong in **KZ 857** (`Einkünfte aus nicht verbrieften Derivaten`).
- Bond coupon interest (*Zinserträge aus Wertpapieren*, §27 Abs. 2) belongs in **KZ 863** alongside dividends — the BMF E1kv 2025 form lists both under section 1.3.1. There is **no KZ 409** on the form; do not emit it. (The parser still splits `bond_interest` from `bank_interest` because they fall into different baskets — 27.5% vs 25% — but on the E1kv both 863 and dividends share the cell.)
- Do not auto-file securitised derivatives (WAR, IOPT) as KZ 857. They belong in KZ 995/896 (out of scope) — route them to the manual review queue (`ParsedData.funds`).
- Do not run the engine over a multi-year statement. §27a EStG forbids cross-year offsets for private investors. Use `years_in_parsed()` and reject when more than one year is present, instructing the user to export one Flex Query per year. Earlier years go into `history`, one file per year.
- Do not pool the foreign WHT cap across dividends and bond interest. The cap applies per payer and income type; pooling allows illegal cross-subsidy, even between two dividend payers.
- Do not credit foreign bank-interest WHT at 100%. Apply the treaty rate; Ireland (IBKR Ireland's 20%) and Germany are 0%, so nothing is creditable. 15% is the outer bound for countries without an entry. Excess goes to `TaxResult.excess_wht`.
- Do not route derivative losses into KZ 892. KZ 892 is **Substanzverluste only** (§27 Abs 3 stocks/ETFs/bonds and foreign cash). Non-securitised derivative gains AND losses go into KZ 857 as a signed net (§27a Abs. 2, form section 1.1.2 — taxed at the general tariff, NOT the 27.5% special rate). Do not relabel KZ 857 as §27 Abs 4 / 27.5%; the §27 Abs 4 special-rate derivative cells (982/995/895/896) require securitised instruments or freiwilliger Steuerabzug.
- Do not file Payment in Lieu rows as Auslandsdividenden. PIL is a securities-lending Surrogat (EStR Rz 6228), not §27 Abs 2 dividend — route it to `ParsedData.pil_payments`, never into KZ 863. It enters KZ 857 only when the person switches on `lending_to_tariff` (§27a Abs. 2 Z 5 EStG).
- Do not net derivatives with shares, dividends or bank interest, and do not price them at 27.5%.
- Do not tax currency gains at 27.5% and do not offset losses against bank interest to reach them. KZ 865 is 25% and sits in the loss offset; KZ 861 is 25% and does not.
- Do not treat a negative cash balance as an asset, and do not count a withheld tax as spent currency.
- Do not subtract margin interest, ADR fees or other fees from income. They go to `ParsedData.expenses`.
- Do not run the average cost per ticker. The key is the ISIN (§27a Abs. 4 Z 3 EStG).
- Do not silently drop `CorporateAction` nodes. Surface splits, spin-offs, mergers, name changes via `ParsedData.corporate_actions` → `TaxResult.corporate_actions`. The engine never adjusts the cost basis on its own; it applies only splits the person confirmed. Corporate actions in earlier-year files count too.
- Do not exempt all units of a marked Altbestand ISIN when the user supplies a quantity. Only the entered quantity is exempt; SELLs above that quantity hit the taxable Neubestand pool.
