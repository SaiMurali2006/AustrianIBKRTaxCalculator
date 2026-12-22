# Austrian KESt Tax Engine

Web dashboard that ingests brokerage statement data, calculates Austrian tax on capital
income (27.5% securities, 25% bank interest, personal tariff for options), and maps results to
**E1kv** form *Kennzahlen* using the codes from the official BMF E1kv 2025 form. Includes an
**E1kv simulator**, a **year-end planner** and **ETF taxation** from OeKB figures. Supports **IBKR Flex
Query XML** today; adding a new broker is one file + two registry lines.

> ⚠️ **Calculation aid only — not tax advice.** Per §39 Abs 1 EStG all foreign-broker capital
> income above EUR 22 must be declared in your annual return (E1 + E1kv). Consult a qualified
> Austrian tax professional before filing.

---

## Architecture

A frozen Python tax engine, a thin FastAPI backend that only serializes, and a React UI:

```
Broker XML → parsers/<broker>.py → models.ParsedData
                                      ↓
                       tax_engine.TaxAggregator → models.TaxResult
                                      ↓
                  backend/ (FastAPI)  — serializes ParsedData/TaxResult → JSON (NO tax logic)
                                      ↓
                  frontend/ (React + TS + plain CSS)  — Apex Design Language UI
```

- **Engine** (`models.py`, `parsers/`, `tax_engine.py`, `currency_provider.py`) — the single
  source of truth for all tax/E1kv logic. Standard library + pandas only.
- **Backend** (`backend/`) — FastAPI. Parses → serializes. Adds **no** tax logic.
- **Frontend** (`frontend/`) — Vite + React + TypeScript implementing the **Apex Design
  Language** (`Design.md`): `color-mix()` token theme, live light/dark/system + accent switcher,
  ECharts. Plain CSS custom properties — no CSS framework.

The Streamlit UI (`app.py` + `styles.py`) was retired in the Apex migration. See
[`CLAUDE.md`](CLAUDE.md) for the full engine contract and [`Design.md`](Design.md) for the
binding visual contract.

---

## Prerequisites

- **Python 3.12** with a virtual environment at `venv/`
- **Node.js 18+** (developed on Node 22) and npm

---

## Running locally

Two processes, both started **from the repo root** (so the engine's absolute imports resolve).

### 1. Backend (FastAPI) — terminal 1

```powershell
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt          # first run only
uvicorn backend.main:app --reload --port 8000
```

### 2. Frontend (Vite dev server) — terminal 2

```powershell
npm install --prefix frontend            # first run only
npm run dev --prefix frontend
```

Open **http://localhost:5173**. Vite proxies `/api` → `http://127.0.0.1:8000`, so **both
processes must be running**.

**Quick preview:** toggle **“Use embedded sample”** in the dashboard — it loads built-in demo
data, no upload required.

### Using your own statement

In IBKR: **Reports → Flex Queries**, create a query with these sections and all their fields,
run it, and download the **XML**. Set the date format to `yyyyMMdd`.

| Section | Needed for |
|---|---|
| Account Information | the account's base currency |
| Trades (level: Execution) | gains, including currency conversions; *Sub Category* tells ETFs from shares, *Notes/Codes* marks exercised options, *Underlying Symbol* links them to shares |
| Cash Transactions (level: Detail) | dividends, interest, withholding tax |
| Corporate Actions | splits |
| Open Positions | checking holdings, year-end planner |
| Cash Report | opening and closing balance per currency, for currency gains |

Upload it via *Choose file…*; the **✕** next
to the file, or **Clear** in the input card, resets everything. Export **one Flex Query per
calendar year** — §27a EStG forbids cross-year loss offsets for private investors, and the
engine rejects multi-year statements (HTTP 422). Shares bought in an earlier year need that
year's file too: add it under *Earlier years*. It only supplies what you paid.

---

## Other commands

| Task | Command |
|---|---|
| Engine smoke test (no server) | `python smoke_test.py` |
| Accuracy tests (offline, about 15 seconds) | `python accuracy_test.py` |
| Frontend type-check + production build | `npm run build --prefix frontend` |
| Frontend preview of the build | `npm run preview --prefix frontend` |

---

## API surface (`backend/main.py`)

| Method | Route | Purpose |
|---|---|---|
| `GET`  | `/api/brokers` | List brokers `[{name, hasSample}]` from the registry |
| `POST` | `/api/parse` | Multipart `broker` + `file` **or** `use_sample`, optional `history` files (one per earlier year). Returns `{parseKey, years, history, splits, fundIsins, …}`. **422** on a multi-year statement |
| `POST` | `/api/calculate` | JSON with `parseKey`, `historyKeys` and the person's answers (profile, fund reports, confirmed splits, opening positions, …) → serialized `TaxResult` + `calcKey` |
| `POST` | `/api/plan` | As above plus `sales` → tax before and after the planned sales |
| `GET`  | `/api/e1kv-form` | Form layout and supported tax years |
| `POST` | `/api/simulate` | `{fields, year, profile}` → tax on a filled-in E1kv |
| `GET`  | `/api/export/{kind}?calcKey=` | `kind ∈ {e1kv, audit, manual}` → streamed `text/csv` |

A two-step in-memory cache mirrors the engine's old session caching: parse is keyed by the
statement's md5; calculate is keyed additionally by the options, so toggling fees or the
Altbestand selection recalculates without re-parsing.

---

## Tax model (summary)

| Kennzahl | Meaning | Basket |
|---|---|---|
| `994` | Foreign stock/ETF/bond realized **gains** (Substanzgewinne) | 27.5% |
| `865` | **Currency gains** on foreign cash (§27 Abs 3, form note 8) | **25%** |
| `892` | Foreign stock/ETF/bond and currency **losses** (§27 Abs 3) | 27.5% |
| `857` | Non-securitised **derivatives** w/o freiwilliger Steuerabzug — gains AND losses, signed net (§27a Abs. 2) | **General tariff** |
| `863` | Foreign **dividends** + **bond coupon interest** (§27 Abs. 2) | 27.5% |
| `898` / `937` | ETF **distributions** / **deemed distributions** (§186 InvFG) | 27.5% |
| `861` | Foreign **bank deposit interest** | **25%** |
| `998` | Creditable foreign WHT (27.5% basket), capped at the **treaty rate per payer** | — |
| `901` | Creditable foreign WHT (25% basket) | — |

- **Three pots, no cross-netting:** securities and foreign cash (27.5% and 25%), bank interest
  (25%), tariff for options. Losses offset gains of the same pot and year only.
- **Foreign cash:** converting a balance into euro, or paying for shares with it, is a taxable
  exchange (EStR Rz 6201 to 6201b). The engine keeps a moving average per currency; margin loans
  are tracked but not taxed. The opening balance needs the earlier years or your average rate.
- **Options** are priced at your marginal rate once you enter your other income, including the
  EUR 730 allowance for employees. Exercised options move their premium into the shares.
- **WHT credit** is capped per payer at the treaty rate and shrinks when losses consume the
  income. The rest is shown as reclaimable abroad or lost.
- **Fees** on shares are not deductible (§20 Abs. 2 EStG); a toggle includes them for business
  accounts. Option commissions are always deducted.
- **Filing checks** list everything that still stands between the figures and a filed return.
- **Pre-2011 Altbestand** (§124b Z 185 EStG) is exempt — mark ISINs (and optional per-ISIN
  quantities) in the dashboard; SELLs deplete the exempt pool first.
- **ETFs** need the yearly OeKB figures, entered under *ETFs & Funds*. **Splits** apply after you
  confirm them. **Mutual funds, futures, bonds and warrants** go to the manual queue.
- **FX:** ECB reference rate for the trade date → nearest prior business day → IBKR
  `fxRateToBase` → `1.0` fallback. Never crashes; every value carries an FX-source audit record.

Full legal rationale and Kennzahl notes live in [`CLAUDE.md`](CLAUDE.md).

---

## Frontend views

- **Executive Summary** — total tax, filing checks, the Kennzahlen with a copy button in
  FinanzOnline format, and the calculation.
- **E1kv Simulator** — the form's own layout: type amounts into the Kennzahlen and see the tax.
  Works without a statement, or fills itself from one.
- **Year-end Planner** — tax effect of selling each holding, and of any combination of sales.
- **ETFs & Funds** — OeKB figures per fund, or the flat rate for non-reporting funds.
- **Detailed Audit Trail** — every line with rate, source, cost basis and Kennzahl, plus the
  manual, lending, corporate-action and earlier-year queues.
- **Performance** — realized STK/OPT trades: result, fees, tax and top holdings.
- **Tax Pot** — a running KeSt set-aside tracker. Walks **every taxable event** (stock/option
  realizations, dividends, bond/bank interest, WHT credits) in date order and recomputes the full
  §27a liability after each, so the pot reflects within-basket gain/loss netting and WHT
  credits as they accrue — the final pot equals the total due. Options run in a second line. Shows the running pot,
  each event's tax **delta** (negative when a loss offsets prior gains and the pot shrinks), and a
  **To Taxable Again** figure: when accumulated losses drive a basket negative, the amount future
  trades must earn back before any new tax is owed. Hero StatCards + a pot-over-time chart + an
  event ledger.

Theme is switched from the **logo badge** (top-left): light / dark / system + 8 accent presets +
a custom hex input, persisted to `localStorage`. The whole UI (and every chart) recolors live.

---

## Adding a new broker

1. Create `parsers/<broker_slug>.py` exposing `parse(source: str | Path | bytes) -> ParsedData`.
2. Map your broker's fields to `models.TRADE_COLUMNS` / `models.CASH_COLUMNS`.
3. Add one entry each to `BROKER_REGISTRY` (and optionally `BROKER_SAMPLES`) in
   `parsers/__init__.py`.

The tax engine, backend, and UI require zero changes — the UI populates the broker selector from
`/api/brokers`.

---

## Project layout

```
models.py            ParsedData / TaxResult / column constants
parsers/             broker parsers + BROKER_REGISTRY (ibkr_flex.py)
tax_engine.py        TaxAggregator, E1kv mapping, filing checks, simulator (broker-agnostic)
tax_tables.py        income-tax tariff per year, exemptions, treaty rates
currency_provider.py ECB EUR conversion + cache
backend/
  main.py            FastAPI endpoints + two-step cache
  serialize.py       DataFrame/dataclass → JSON (+ performance & tax_timeline blocks)
frontend/
  src/theme/         tokens.css, ThemeProvider, onAccent, chartTheme
  src/components/    AppShell (+LogoBadge/ThemePopover/SegmentedControl), primitives, Chart, icons
  src/views/         Controls, Adjustments, ExecutiveSummary, Simulator, Planner, Funds,
                     AuditTrail, Performance, TaxPot
  src/api/           client.ts (typed fetch wrapper), amounts.ts (number input)
smoke_test.py        engine verification
accuracy_test.py     hand-calculated cases + random years against a second implementation
```
