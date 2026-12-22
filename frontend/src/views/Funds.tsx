import { SegmentedControl } from "../components/AppShell";
import { AmountInput, Button, Card, EmptyState, eur, Notice, StatCard } from "../components/primitives";
import { IconClose, IconFund } from "../components/icons";
import { isoDate } from "../api/amounts";
import type { CalcResult, FundReport, ParseResult } from "../api/client";

export type FundDraft = FundReport & { id: number };

const CURRENCIES = ["EUR", "USD", "GBP", "CHF", "JPY", "SEK", "NOK", "DKK", "CAD", "AUD"];

export function Funds({
  result,
  parse,
  reports,
  setReports,
}: {
  result: CalcResult;
  parse: ParseResult;
  reports: FundDraft[];
  setReports: (r: FundDraft[]) => void;
}) {
  const names = new Map<string, string>(parse.altbestandCandidates.map((c) => [c.isin, c.symbol]));
  result.positions.forEach((p) => p.isin && names.set(p.isin, p.symbol));
  const funds = new Set([...parse.fundIsins, ...result.positions.filter((p) => p.is_fund && p.isin).map((p) => p.isin)]);
  const others = [...names.keys()].filter((i) => !funds.has(i));
  const year = result.tax_year ?? new Date().getFullYear() - 1;

  const add = (isin: string) =>
    setReports([
      ...reports,
      {
        id: Math.max(0, ...reports.map((r) => r.id)) + 1, isin, date: "", deemedIncomePs: 0, distributionPs: 0,
        creditableWhtPs: 0, basisCorrectionPs: 0, nonReporting: false, firstPrice: 0, lastPrice: 0, currency: "EUR",
      },
    ]);
  const patch = (id: number, p: Partial<FundDraft>) => setReports(reports.map((r) => (r.id === id ? { ...r, ...p } : r)));

  const field = (r: FundDraft, key: "deemedIncomePs" | "distributionPs" | "creditableWhtPs" | "basisCorrectionPs" | "firstPrice" | "lastPrice", label: string, signed = false) => (
    <div>
      <span className="field-label">{label}</span>
      <AmountInput kind="exact" placeholder="0" label={`${label}, ${names.get(r.isin) ?? r.isin}`} signed={signed}
        value={r[key] === 0 ? null : r[key]} onChange={(v) => patch(r.id, { [key]: v ?? 0 })} />
    </div>
  );

  if (names.size === 0) {
    return (
      <div className="view">
        <EmptyState icon={<IconFund size={28} />} title="No holdings found" body="Upload a statement with ETFs or funds to add their yearly tax figures." />
      </div>
    );
  }

  return (
    <div className="view">
      <span className="eyebrow">§186 InvFG</span>
      <h1 className="page-title">ETFs &amp; Funds</h1>
      <p className="subtitle">
        Austria taxes funds every year on income they keep, even if you sell nothing. Copy the figures for private
        investors from the fund's OeKB report. The engine turns them into KZ 937, 898 and 998 and raises your cost
        basis so the same income is not taxed again when you sell.
      </p>

      <div className="grid grid--3" style={{ marginTop: 16 }}>
        <StatCard label="KZ 937 · Deemed distributions" value={eur(result.fund_deemed_total)} pulseKey={result.fund_deemed_total} />
        <StatCard label="KZ 898 · Distributions" value={eur(result.fund_distribution_total)} pulseKey={result.fund_distribution_total} />
        <StatCard label="Funds with a report" value={`${new Set(reports.map((r) => r.isin).filter((i) => funds.has(i))).size} of ${funds.size}`} />
      </div>

      <div className="section-label">Add a report</div>
      <div className="chips">
        {[...funds].map((isin) => (
          <button key={isin} className="chip" onClick={() => add(isin)}>+ {names.get(isin) ?? isin}</button>
        ))}
        {others.length > 0 && (
          <select className="select select--inline" value="" aria-label="Add a report for another holding"
            onChange={(e) => e.target.value && add(e.target.value)}>
            <option value="">Another holding…</option>
            {others.map((i) => <option key={i} value={i}>{names.get(i)} — {i}</option>)}
          </select>
        )}
      </div>

      <div className="stack" style={{ gap: 12, marginTop: 12 }}>
        {reports.map((r) => {
          const booked = result.audit.filter((a) => a.buy_sell === "FUND" && a.isin === r.isin && (r.nonReporting || a.date === r.date));
          return (
            <Card key={r.id}>
              <div className="row-between">
                <h2 className="card-title">{names.get(r.isin) ?? r.isin} <span className="statcard__sub">{r.isin}</span></h2>
                <Button variant="icon" aria-label="Remove report" onClick={() => setReports(reports.filter((x) => x.id !== r.id))}>
                  <IconClose size={15} />
                </Button>
              </div>
              <div className="toolbar">
                <SegmentedControl<"yes" | "no">
                  options={[{ value: "yes", label: "Reporting fund" }, { value: "no", label: "Non-reporting fund" }]}
                  value={r.nonReporting ? "no" : "yes"}
                  onChange={(v) => patch(r.id, { nonReporting: v === "no", date: v === "no" ? `${year}1231` : "" })}
                />
                <div>
                  <span className="field-label">Currency of the figures</span>
                  <select className="select" aria-label="Currency of the figures" value={r.currency} onChange={(e) => patch(r.id, { currency: e.target.value })}>
                    {CURRENCIES.map((c) => <option key={c}>{c}</option>)}
                  </select>
                </div>
                {!r.nonReporting && (
                  <div>
                    <span className="field-label">Date of the income</span>
                    <input className="input" type="date" aria-label="Date of the income" value={isoDate(r.date)}
                      onChange={(e) => patch(r.id, { date: e.target.value.replace(/-/g, "") })} />
                  </div>
                )}
              </div>
              {r.nonReporting ? (
                <div className="grid grid--2">
                  {field(r, "firstPrice", `First price of ${year}`)}
                  {field(r, "lastPrice", `Last price of ${year}`)}
                </div>
              ) : (
                <div className="grid grid--2">
                  {field(r, "deemedIncomePs", "Deemed distribution per share (KZ 937)")}
                  {field(r, "distributionPs", "Taxable distribution per share (KZ 898)")}
                  {field(r, "creditableWhtPs", "Creditable foreign tax per share (KZ 998)")}
                  {field(r, "basisCorrectionPs", "Cost basis correction per share", true)}
                </div>
              )}
              <div className="statcard__sub">
                {!r.nonReporting && !r.date
                  ? "Enter the date. Until then this report is ignored."
                  : booked.length
                    ? booked.map((b) => `KZ ${b.e1kv_field}: ${eur(Math.abs(Number(b.e1kv_field === "998" ? b.price_eur : b.realized_pnl_eur)))}`).join(" · ")
                    : isoDate(r.date).startsWith(String(year))
                      ? "No tax effect yet: no figures, or no shares held on that date."
                      : "Earlier year: only the cost basis correction counts."}
              </div>
            </Card>
          );
        })}
      </div>

      <Notice kind="info">
        A taxable distribution entered here replaces the cash dividend from the statement. Non-reporting funds use the
        flat rate: 90% of the year's price gain, at least 10% of the last price, on the shares held on 31 December.
      </Notice>
    </div>
  );
}
