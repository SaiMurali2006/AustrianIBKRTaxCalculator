import { useEffect, useMemo, useState } from "react";
import { AmountInput, Button, Card, eur, Notice, Toggle } from "../components/primitives";
import { getE1kvForm, simulate, type CalcResult, type E1kvForm, type Profile, type Simulation } from "../api/client";

export type FormValues = Record<string, number>;

const percent = (rate: number) => `${(rate * 100).toLocaleString("en-US", { maximumFractionDigits: 1 })}%`;

function Line({ label, value, strong, note }: { label: string; value: string; strong?: boolean; note?: string }) {
  return (
    <div className={`sum-line ${strong ? "sum-line--strong" : ""}`}>
      <div>
        {label}
        {note && <div className="statcard__sub">{note}</div>}
      </div>
      <span className="mono">{value}</span>
    </div>
  );
}

export function Simulator({
  values,
  setValues,
  year,
  setYear,
  profile,
  setProfile,
  result,
}: {
  values: FormValues;
  setValues: (v: FormValues) => void;
  year: number;
  setYear: (y: number) => void;
  profile: Profile;
  setProfile: (p: Profile) => void;
  result: CalcResult | null;
}) {
  const [form, setForm] = useState<E1kvForm | null>(null);
  const [sim, setSim] = useState<Simulation | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getE1kvForm().then(setForm).catch((e) => setError(e.message));
  }, []);

  const signature = useMemo(() => JSON.stringify({ fields: values, year, profile }), [values, year, profile]);
  useEffect(() => {
    const abort = new AbortController();
    const timer = setTimeout(() => {
      simulate(JSON.parse(signature), abort.signal)
        .then((s) => {
          setSim(s);
          setError(null);
        })
        .catch((e) => e.name !== "AbortError" && setError(e.message));
    }, 180);
    return () => {
      clearTimeout(timer);
      abort.abort();
    };
  }, [signature]);

  const setField = (kz: string, v: number | null) => {
    const next = { ...values };
    if (v === null || v === 0) delete next[kz];
    else next[kz] = v;
    setValues(next);
  };

  const fill = () => {
    if (!result) return;
    setValues(Object.fromEntries(Object.entries(result.e1kv_fields).filter(([, v]) => v !== 0)));
    if (result.tax_year) setYear(result.tax_year);
  };

  const cell = (kz: string | undefined, label: string, column: string, signed?: boolean) =>
    kz ? (
      <div className="kz-cell">
        <span className="kz">{kz}</span>
        <AmountInput label={`KZ ${kz}, ${label}, ${column}`} value={values[kz] ?? null} onChange={(v) => setField(kz, v)} signed={signed} />
      </div>
    ) : (
      <div />
    );

  const refund = sim !== null && sim.balance < 0;
  const option = sim?.regular_option;

  return (
    <div className="view">
      <span className="eyebrow">Try the form</span>
      <h1 className="page-title">E1kv Simulator</h1>
      <p className="subtitle">
        Type amounts into the same Kennzahlen as on the official E1kv form and see the tax at once. The layout follows
        the 2025 form. Nothing is stored or sent to the tax office.
      </p>

      <div className="toolbar">
        <div>
          <label className="field-label" htmlFor="sim-year">Tax year</label>
          <select id="sim-year" className="select" value={year} onChange={(e) => setYear(Number(e.target.value))}>
            {(form?.years ?? [year]).map((y) => <option key={y}>{y}</option>)}
          </select>
        </div>
        <div>
          <span className="field-label">Other taxable income (EUR / year)</span>
          <AmountInput label="Other taxable income per year" value={profile.otherIncome}
            onChange={(v) => setProfile({ ...profile, otherIncome: v })} placeholder="not given" />
        </div>
        <Toggle label="I am an employee" checked={profile.employee} onChange={(v) => setProfile({ ...profile, employee: v })}
          tip="Employees get the Veranlagungsfreibetrag: up to EUR 730 of tariff income stays untaxed (§39 Abs. 5 EStG)." />
        <div className="toolbar__actions">
          <Button onClick={fill} disabled={!result} title={result ? "Copy the calculated Kennzahlen" : "Load a statement first"}>
            Fill from my statement
          </Button>
          <Button onClick={() => setValues({})}>Clear form</Button>
        </div>
      </div>

      {error && <Notice kind="warn">{error}</Notice>}

      <div className="sim">
        <div className="stack" style={{ gap: 12 }}>
          {form?.sections.map((section) => (
            <Card key={section.id}>
              <div className="sheet__head">
                <span className="kz">{section.id}</span>
                <h2>{section.title}</h2>
              </div>
              <div className="sheet__row sheet__row--head">
                <div />
                <div className="field-label">KESt withheld in Austria</div>
                <div className="field-label">No KESt withheld (e.g. IBKR)</div>
              </div>
              {section.rows.map((r) => (
                <div className="sheet__row" key={r.label}>
                  <div className="sheet__label">{r.label}</div>
                  {cell(r.kest, r.label, "KESt withheld", r.signed)}
                  {cell(r.none, r.label, "no KESt withheld", r.signed)}
                </div>
              ))}
            </Card>
          ))}
        </div>

        <aside className="sim__result" aria-live="polite">
          <Card>
            <div className="statcard__label">{refund ? "You get back" : "You owe"}</div>
            <div className={`statcard__value ${refund ? "pos" : sim && sim.balance > 0 ? "neg" : ""}`}>
              {sim ? eur(Math.abs(sim.balance)) : "…"}
            </div>
            <div className="statcard__sub">
              {sim && `Assessed in full euros: EUR ${Math.abs(sim.assessed).toLocaleString("en-US")}`}
            </div>
            {sim && (
              <div style={{ marginTop: 12 }}>
                <Line label="27.5% income" note={`on ${eur(sim.taxable_275)}`} value={eur(sim.tax_275)} />
                <Line label="25% income" note={`on ${eur(sim.taxable_25)}`} value={eur(sim.tax_25)} />
                <Line
                  label="Tariff income"
                  note={`on ${eur(sim.tariff_income)}${sim.marginal_rate !== null && sim.tariff_income > 0 ? `, top rate ${percent(sim.marginal_rate)}` : ""}`}
                  value={sim.tariff_tax === null ? "not priced" : eur(sim.tariff_tax)}
                />
                <Line label="Foreign tax credited" value={`−${eur(sim.credits)}`} />
                <Line label="Already withheld" value={`−${eur(sim.withheld)}`} />
                <Line strong label={refund ? "Refund" : "Balance"} value={eur(Math.abs(sim.balance))} />
              </div>
            )}
          </Card>

          {sim && sim.losses_used > 0 && (
            <Notice kind="ok">{eur(sim.losses_used)} of losses reduce your taxable income.</Notice>
          )}
          {sim?.notes.map((n) => <Notice kind="info" key={n}>{n}</Notice>)}
          {option && (
            <Notice kind={option.recommended ? "ok" : "info"}>
              {option.recommended
                ? `Regelbesteuerung (KZ 189, taxing everything at your tariff) would save ${eur(option.saving)}.`
                : `Regelbesteuerung would cost ${eur(-option.saving)} more. Keep the special rate.`}
            </Notice>
          )}
        </aside>
      </div>
    </div>
  );
}
