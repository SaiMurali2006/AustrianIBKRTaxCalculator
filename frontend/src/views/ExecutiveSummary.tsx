import { Button, Card, CopyValue, Disclosure, eur, Notice, Pill, StatCard } from "../components/primitives";
import { ChartCard } from "../components/Chart";
import { IconInfo, IconWarn } from "../components/icons";
import { baseAxis, baseTooltip } from "../theme/chartTheme";
import { exportUrl, type CalcResult, type Check } from "../api/client";

const FIELDS: [string, string, string][] = [
  ["994", "Substanzgewinne", "Gains on shares, ETFs and bonds · 27.5%"],
  ["865", "Überschüsse 25%", "Currency gains on foreign cash · 25%"],
  ["892", "Substanzverluste", "Losses on shares, ETFs, bonds and foreign cash, as a positive number"],
  ["863", "Dividenden, Zinsen aus Wertpapieren", "Gross, before foreign tax · 27.5%"],
  ["898", "Fondsausschüttungen", "ETF and fund distributions · 27.5%"],
  ["937", "Ausschüttungsgleiche Erträge", "Income your funds kept · 27.5%"],
  ["861", "Zinsen aus Geldeinlagen", "Broker interest on cash · 25%"],
  ["857", "Nicht verbriefte Derivate", "Options, net of commissions · your tariff"],
  ["998", "Anrechenbare Quellensteuer", "Creditable foreign tax on 27.5% income"],
  ["901", "Anrechenbare Quellensteuer", "Creditable foreign tax on 25% income"],
];

const amount = (v: number) => v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

function CheckItem({ check }: { check: Check }) {
  const Icon = check.severity === "info" ? IconInfo : IconWarn;
  return (
    <li className={`check check--${check.severity}`}>
      <Icon size={16} />
      <div>
        <strong>{check.title}</strong>
        <div className="check__detail">{check.detail}</div>
      </div>
    </li>
  );
}

function Readiness({ checks }: { checks: Check[] }) {
  const of = (s: Check["severity"]) => checks.filter((c) => c.severity === s);
  const critical = of("critical");
  const warnings = of("warning");
  const infos = of("info");
  return (
    <Card className="readiness">
      <h2 className="card-title">
        {critical.length > 0
          ? `Not ready to file: ${critical.length} ${critical.length === 1 ? "problem" : "problems"} to solve`
          : warnings.length > 0
            ? `No blocking problems, ${warnings.length} ${warnings.length === 1 ? "point" : "points"} to check`
            : "No open points found"}
      </h2>
      {critical.length > 0 && <ul className="checks">{critical.map((c) => <CheckItem key={c.code + c.title} check={c} />)}</ul>}
      {warnings.length > 0 && <ul className="checks">{warnings.map((c) => <CheckItem key={c.code + c.title} check={c} />)}</ul>}
      {infos.length > 0 && (
        <Disclosure title={`Good to know (${infos.length})`}>
          <ul className="checks">{infos.map((c) => <CheckItem key={c.code + c.title} check={c} />)}</ul>
        </Disclosure>
      )}
    </Card>
  );
}

export function ExecutiveSummary({ result, includeFees }: { result: CalcResult; includeFees: boolean }) {
  const year = result.tax_year ? String(result.tax_year) : "unknown year";
  const option = result.regular_option;
  const unpriced = result.tariff_income > 0 && result.tariff_tax === null;

  return (
    <div className="view">
      <span className="eyebrow">Austria E1kv · {year}</span>
      <h1 className="page-title">Your capital income tax</h1>

      <div className="grid grid--3" style={{ marginTop: 12 }}>
        <StatCard label={unpriced ? "Tax due, options excluded" : "Total tax due"} value={eur(result.total_due)} tone={result.total_due > 0 ? "neg" : undefined}
          pulseKey={result.total_due}
          sub={result.below_threshold ? "Within the EUR 22 exemption" : "After foreign tax credit"} />
        <StatCard label="At special rates" value={eur(result.tax_due)} pulseKey={result.tax_due}
          sub="27.5% on securities, 25% on cash interest and currency gains" />
        <StatCard label="Options at your tariff" pulseKey={result.tariff_tax ?? -1}
          value={result.tariff_tax === null ? (unpriced ? "Not priced" : eur(0)) : eur(result.tariff_tax)}
          sub={unpriced ? `Enter your other income to price ${eur(result.tariff_income)}` : `On ${eur(Math.max(0, result.tariff_income))}`} />
      </div>

      <Readiness checks={result.checks} />

      {option?.recommended && (
        <Notice kind="ok">
          Regelbesteuerung (KZ 189) would save {eur(option.saving)}: taxing all special-rate income at your tariff costs{" "}
          {eur(option.regular_tax)} instead of {eur(option.special_tax)}. A sole-earner or child credit of your partner can
          change this; check before choosing it.
        </Notice>
      )}
      {result.excluded_isins.length > 0 && (
        <Notice kind="ok">Pre-2011 Altbestand left out: {result.excluded_isins.join(", ")}</Notice>
      )}

      <div className="grid grid--2" style={{ marginTop: 12 }}>
        <Card>
          <h2 className="card-title">Copy into FinanzOnline</h2>
          <table className="kz-table">
            <tbody>
              {FIELDS.map(([kz, german, english]) => {
                const value = result.e1kv_fields[kz] ?? 0;
                return (
                  <tr key={kz} className={value === 0 ? "is-empty" : ""}>
                    <td><span className="kz">{kz}</span></td>
                    <td>{german}<div className="statcard__sub">{english}</div></td>
                    <td className="mono kz-table__value">{value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</td>
                    <td>{value !== 0 && <CopyValue value={value} />}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          <a href={exportUrl("e1kv", result.calcKey)}><Button variant="primary">Download E1kv CSV</Button></a>
        </Card>
        <ChartCard
          title="Result by category (EUR)"
          height={420}
          build={(t) => {
            const entries = Object.entries(result.category_totals).reverse();
            return {
              tooltip: { trigger: "axis", axisPointer: { type: "shadow" }, ...baseTooltip(t) },
              grid: { left: 8, right: 24, top: 8, bottom: 8, containLabel: true },
              xAxis: { type: "value", ...baseAxis(t) },
              yAxis: { type: "category", data: entries.map(([k]) => k), ...baseAxis(t), splitLine: { show: false } },
              series: [
                {
                  type: "bar",
                  barMaxWidth: 22,
                  data: entries.map(([, v]) => ({
                    value: v,
                    itemStyle: { color: v >= 0 ? t.positive : t.danger, borderRadius: v >= 0 ? [0, 4, 4, 0] : [4, 0, 0, 4] },
                  })),
                },
              ],
            };
          }}
        />
      </div>

      <Disclosure title="How the tax was calculated">
        <table className="kz-table">
          <thead>
            <tr><th>Pot</th><th>Taxable</th><th>Foreign tax credited</th><th>Tax</th></tr>
          </thead>
          <tbody>
            <tr>
              <td>27.5% · securities, funds, dividends</td>
              <td className="mono">{eur(result.taxable_27)}</td>
              <td className="mono">{eur(result.foreign_tax_credit_27)}</td>
              <td className="mono" rowSpan={2}>{eur(result.tax_due)}</td>
            </tr>
            <tr>
              <td>25% · interest on cash, currency gains</td>
              <td className="mono">{eur(result.taxable_25)}</td>
              <td className="mono">{eur(result.foreign_tax_credit_25)}</td>
            </tr>
            <tr>
              <td>Tariff · options</td>
              <td className="mono">{eur(Math.max(0, result.tariff_income))}</td>
              <td className="mono">—</td>
              <td className="mono">{result.tariff_tax === null ? "not priced" : eur(result.tariff_tax)}</td>
            </tr>
          </tbody>
        </table>
        <div className="pill-row" style={{ marginTop: 12 }}>
          <Pill>{includeFees ? "Share fees: deducted (business account)" : "Share fees: not deducted (§20 Abs. 2 EStG)"}</Pill>
          <Pill>Option fees: deducted</Pill>
          {result.unused_loss > 0 && <Pill>Unused losses: {eur(result.unused_loss)}</Pill>}
          {result.wht_above_cap > 0 && <Pill>Reclaim abroad: {eur(result.wht_above_cap)}</Pill>}
          {result.wht_lost_to_offset > 0 && <Pill>Credit lost to losses: {eur(result.wht_lost_to_offset)}</Pill>}
        </div>
        <p className="subtitle" style={{ marginTop: 12 }}>
          Losses never reduce interest on cash or option income (§27 Abs. 8 EStG). They reduce 27.5% income without foreign
          tax first, then currency gains, so as much of the foreign tax credit as possible survives.
        </p>
      </Disclosure>

      {result.currency_accounts.length > 0 && (
        <Disclosure title="Foreign cash">
          <table className="kz-table">
            <thead>
              <tr><th>Currency</th><th>Start</th><th>End</th><th>End per broker</th><th>Average cost (EUR)</th><th>Gain</th><th>Loss</th></tr>
            </thead>
            <tbody>
              {result.currency_accounts.map((a) => (
                <tr key={a.currency}>
                  <td><strong>{a.currency}</strong></td>
                  <td className="mono">{amount(a.opening)}</td>
                  <td className="mono">{amount(a.balance)}</td>
                  <td className="mono">{a.broker_balance === null ? "—" : amount(a.broker_balance)}</td>
                  <td className="mono">{a.balance > 0 ? a.avg_cost_eur.toFixed(4) : "—"}</td>
                  <td className="mono">{eur(a.gain_eur)}</td>
                  <td className="mono">{eur(Math.abs(a.loss_eur))}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="subtitle" style={{ marginTop: 12 }}>
            Converting foreign cash into euro, or paying for shares with it, is a taxable exchange (EStR Rz 6201 to 6201b).
            Each booking is in the audit trail under category FX.
          </p>
        </Disclosure>
      )}
    </div>
  );
}
