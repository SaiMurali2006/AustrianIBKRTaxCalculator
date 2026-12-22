// Typed fetch wrapper for the FastAPI backend. Vite proxies /api → 127.0.0.1:8000.

export interface Broker {
  name: string;
  hasSample: boolean;
}

export interface AltbestandCandidate {
  label: string;
  isin: string;
  symbol: string;
}

export interface SplitCandidate {
  symbol: string;
  isin: string;
  date: string;
  ratio: number;
  description: string;
}

export interface ParseResult {
  parseKey: string;
  years: number[];
  history: { key: string; name: string; year: number }[];
  splits: SplitCandidate[];
  fundIsins: string[];
  hasLending: boolean;
  counts: { stocks: number; options: number; funds: number };
  altbestandCandidates: AltbestandCandidate[];
}

export type Row = Record<string, string | number | null>;

export interface PerfSummary {
  total_pnl: number;
  total_fees: number;
  est_tax: number;
  effective_rate: number;
}

export interface Performance {
  trades: { date: string; symbol: string; category: string; realized_pnl_eur: number; commission_eur: number; cumulative_pnl: number }[];
  monthly: { month: string; gains: number; losses: number; fees: number; est_tax: number }[];
  holdings: { symbol: string; total_pnl: number; total_fees: number; trade_count: number }[];
  summary: PerfSummary;
}

export interface Profile {
  otherIncome: number | null;
  employee: boolean;
  otherNonwage: number;
}

export interface FundReport {
  isin: string;
  date: string;
  deemedIncomePs: number;
  distributionPs: number;
  creditableWhtPs: number;
  basisCorrectionPs: number;
  nonReporting: boolean;
  firstPrice: number;
  lastPrice: number;
  currency: string;
}

export interface CalcRequest {
  parseKey: string;
  historyKeys: string[];
  includeFees: boolean;
  lendingToTariff: boolean;
  excludedIsins: string[];
  altbestandQuantities: Record<string, number>;
  openingPositions: Record<string, { quantity: number; avgCostEur: number }>;
  splits: { isin: string; date: string; ratio: number }[];
  fundReports: FundReport[];
  profile: Profile;
}

export interface Check {
  severity: "critical" | "warning" | "info";
  code: string;
  title: string;
  detail: string;
}

export interface RegularOption {
  special_tax: number;
  regular_tax: number;
  saving: number;
  recommended: boolean;
  marginal_rate: number;
}

export interface Position {
  symbol: string;
  isin: string;
  is_fund: boolean;
  quantity: number;
  avg_cost_eur: number;
  broker_quantity: number | null;
  mark_price_eur: number | null;
  unrealized_eur: number | null;
  tax_effect_eur: number | null;
}

export interface MissingBasis {
  symbol: string;
  isin: string;
  date: string;
  quantity: number;
  proceeds_eur: number;
  basis: "MISSING" | "broker cost";
  assumed_cost_eur: number;
}

export interface CurrencyAccount {
  currency: string;
  opening: number;
  assumed: boolean;
  balance: number;
  avg_cost_eur: number;
  broker_balance: number | null;
  gain_eur: number;
  loss_eur: number;
}

export interface PlanSide {
  tax_due: number;
  total_due: number;
  gains: number;
  losses: number;
  credit: number;
  unused_loss: number;
  missing_basis: boolean;
}

export interface PlannedSale {
  symbol: string;
  isin: string;
  quantity: number;
  priceEur: number;
}

export interface FormRow {
  label: string;
  kest?: string;
  none?: string;
  signed?: boolean;
}

export interface E1kvForm {
  sections: { id: string; title: string; rows: FormRow[] }[];
  years: number[];
}

export interface Simulation {
  taxable_275: number;
  taxable_25: number;
  tariff_income: number;
  tax_275: number;
  tax_25: number;
  tariff_tax: number | null;
  credits: number;
  withheld: number;
  balance: number;
  assessed: number;
  losses_used: number;
  losses_unused: number;
  below_threshold: boolean;
  regular_option: RegularOption | null;
  marginal_rate: number | null;
  notes: string[];
}

export interface CalcResult {
  calcKey: string;
  e1kv_fields: Record<string, number>;
  category_totals: Record<string, number>;
  audit: Row[];
  audit_columns: string[];
  manual_processing: Row[];
  manual_columns: string[];
  pil_payments: Row[];
  pil_columns: string[];
  corporate_actions: Row[];
  corporate_columns: string[];
  tax_timeline: TaxTimelineRow[];
  tax_timeline_columns: string[];
  tax_due: number;
  foreign_tax_credit: number;
  taxable_27: number;
  taxable_25: number;
  stock_gain_total: number;
  stock_loss_total: number;
  deriv_gain_total: number;
  deriv_loss_total: number;
  dividend_total: number;
  bond_interest_total: number;
  bank_interest_total: number;
  excess_wht: number;
  foreign_tax_credit_27: number;
  foreign_tax_credit_25: number;
  fund_distribution_total: number;
  fund_deemed_total: number;
  tariff_income: number;
  tariff_tax: number | null;
  total_due: number;
  wht_above_cap: number;
  wht_lost_to_offset: number;
  non_deductible_total: number;
  unused_loss: number;
  below_threshold: boolean;
  regular_option: RegularOption | null;
  checks: Check[];
  positions: Position[];
  currency_gain_total: number;
  currency_loss_total: number;
  currency_accounts: CurrencyAccount[];
  missing_basis: MissingBasis[];
  prior_year_adjustments: Row[];
  prior_year_columns: string[];
  excluded_isins: string[];
  tax_year: number | null;
  performance: Performance;
}

export interface TaxTimelineRow {
  date: string;
  symbol: string;
  category: string;
  event: string;
  taxable_eur: number;
  basket: string;
  tax_delta: number;
  tax_pot: number;
  tariff_pot: number;
  recover_eur: number;
}

export class ApiError extends Error {}

async function asJson<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : (body.detail?.[0]?.msg ?? detail);
    } catch {
      /* keep statusText */
    }
    throw new ApiError(detail);
  }
  return res.json() as Promise<T>;
}

export async function getBrokers(): Promise<Broker[]> {
  return asJson(await fetch("/api/brokers"));
}

export async function parseStatement(
  broker: string,
  file: File | null,
  useSample: boolean,
  history: File[],
): Promise<ParseResult> {
  const form = new FormData();
  form.append("broker", broker);
  form.append("use_sample", String(useSample));
  if (file) form.append("file", file);
  history.forEach((h) => form.append("history", h));
  return asJson(await fetch("/api/parse", { method: "POST", body: form }));
}

async function postJson<T>(url: string, body: unknown, signal?: AbortSignal): Promise<T> {
  return asJson(
    await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal,
    }),
  );
}

export const calculate = (body: CalcRequest, signal?: AbortSignal) =>
  postJson<CalcResult>("/api/calculate", body, signal);

export const planSales = (body: CalcRequest & { sales: PlannedSale[] }, signal?: AbortSignal) =>
  postJson<{ before: PlanSide; after: PlanSide }>("/api/plan", body, signal);

export const simulate = (
  body: { fields: Record<string, number>; year: number; profile: Profile },
  signal?: AbortSignal,
) => postJson<Simulation>("/api/simulate", body, signal);

export async function getE1kvForm(): Promise<E1kvForm> {
  return asJson(await fetch("/api/e1kv-form"));
}

export function exportUrl(kind: "e1kv" | "audit" | "manual", calcKey: string): string {
  return `/api/export/${kind}?calcKey=${encodeURIComponent(calcKey)}`;
}
