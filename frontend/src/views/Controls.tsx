import { useRef } from "react";
import { AmountInput, Button, Card, Toggle } from "../components/primitives";
import { IconUpload, IconClose } from "../components/icons";
import type { Broker, ParseResult, Profile } from "../api/client";

export interface ControlsState {
  broker: string;
  file: File | null;
  fileName: string;
  useSample: boolean;
  includeFees: boolean;
  excludedIsins: string[];
  altQuantities: Record<string, number>;
  history: File[];
  profile: Profile;
  lendingToTariff: boolean;
  confirmedSplits: string[];
  openings: Record<string, { symbol: string; missing: number; quantity: number | null; avgCostEur: number | null }>;
}

export function Controls({
  brokers,
  parse,
  state,
  set,
  reset,
  busy,
  hasInput,
}: {
  brokers: Broker[];
  parse: ParseResult | null;
  state: ControlsState;
  set: (patch: Partial<ControlsState>) => void;
  reset: () => void;
  busy: boolean;
  hasInput: boolean;
}) {
  const fileRef = useRef<HTMLInputElement>(null);
  const historyRef = useRef<HTMLInputElement>(null);
  const sampleBroker = brokers.find((b) => b.name === state.broker);

  const clearFile = () => {
    if (fileRef.current) fileRef.current.value = "";
    set({ file: null, fileName: "" });
  };

  const toggleIsin = (isin: string) => {
    const has = state.excludedIsins.includes(isin);
    set({ excludedIsins: has ? state.excludedIsins.filter((i) => i !== isin) : [...state.excludedIsins, isin] });
  };

  return (
    <Card className={`stack ${busy ? "card--loading" : ""}`}>
      <div className="row-between">
        <span className="eyebrow">Statement input</span>
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          {busy && <span className="statcard__sub" style={{ margin: 0 }}>working…</span>}
          {hasInput && (
            <Button onClick={reset} title="Clear the uploaded statement and reset">
              <IconClose size={14} />
              Clear
            </Button>
          )}
        </div>
      </div>
      <div className="grid grid--3">
        <div className="stack">
          <label className="field-label">Broker</label>
          <select className="select" value={state.broker} onChange={(e) => set({ broker: e.target.value, file: null, fileName: "" })}>
            {brokers.map((b) => <option key={b.name}>{b.name}</option>)}
          </select>
        </div>

        <div className="stack">
          <label className="field-label">Statement file (XML)</label>
          <input
            ref={fileRef}
            type="file"
            accept=".xml"
            style={{ display: "none" }}
            // Reset the value on every open so re-selecting the SAME file still fires onChange
            // (after a Clear the element keeps its old filename → no change event otherwise).
            onClick={(e) => {
              (e.currentTarget as HTMLInputElement).value = "";
            }}
            onChange={(e) => {
              const f = e.target.files?.[0] ?? null;
              set({ file: f, fileName: f?.name ?? "", useSample: false });
            }}
          />
          <div style={{ display: "flex", gap: 6 }}>
            <Button onClick={() => fileRef.current?.click()} className="grow">
              <IconUpload size={15} />
              <span>{state.fileName || "Choose file…"}</span>
            </Button>
            {state.fileName && (
              <Button variant="icon" onClick={clearFile} title="Remove file">
                <IconClose size={15} />
              </Button>
            )}
          </div>
        </div>

        <div className="stack" style={{ justifyContent: "flex-end", gap: 12 }}>
          <Toggle
            label="Use embedded sample"
            checked={state.useSample}
            onChange={(v) => set({ useSample: v, file: v ? null : state.file, fileName: v ? "" : state.fileName })}
            tip="Load a built-in demonstration file to preview the dashboard without a real statement."
          />
          <Toggle
            label="Deduct share fees (business)"
            checked={state.includeFees}
            onChange={(v) => set({ includeFees: v })}
            tip="Leave off for private accounts: fees on shares are not deductible (§20 Abs. 2 EStG). Option commissions are always deducted, because options are taxed at the tariff."
          />
        </div>
      </div>

      <div className="grid grid--3">
        <div className="stack">
          <label className="field-label">Earlier years (optional)</label>
          <input ref={historyRef} type="file" accept=".xml" multiple style={{ display: "none" }}
            onClick={(e) => { (e.currentTarget as HTMLInputElement).value = ""; }}
            onChange={(e) => {
              const added = [...(e.target.files ?? [])];
              set({ history: [...state.history.filter((h) => !added.some((a) => a.name === h.name)), ...added] });
            }} />
          <Button onClick={() => historyRef.current?.click()} disabled={!hasInput} title="One Flex Query per year. Used only to find what you paid.">
            <IconUpload size={15} />
            Add earlier statements…
          </Button>
          {state.history.length > 0 && (
            <div className="chips">
              {state.history.map((h) => (
                <button key={h.name} className="chip active" title={`Remove ${h.name}`} onClick={() => set({ history: state.history.filter((x) => x !== h) })}>
                  {parse?.history.find((p) => p.name === h.name)?.year ?? h.name}
                  <IconClose size={12} />
                </button>
              ))}
            </div>
          )}
        </div>
        <div className="stack">
          <span className="field-label">Other taxable income (EUR / year)</span>
          <AmountInput label="Other taxable income per year" placeholder="needed for options" value={state.profile.otherIncome}
            onChange={(v) => set({ profile: { ...state.profile, otherIncome: v } })} />
          <div className="statcard__sub" style={{ marginTop: 0 }}>Salary after social insurance and deductions. Stays on this computer.</div>
        </div>
        <div className="stack" style={{ justifyContent: "center" }}>
          <Toggle label="I am an employee" checked={state.profile.employee} onChange={(v) => set({ profile: { ...state.profile, employee: v } })}
            tip="Employees get the Veranlagungsfreibetrag: up to EUR 730 of tariff income stays untaxed (§39 Abs. 5 EStG)." />
        </div>
      </div>

      {!sampleBroker?.hasSample && state.useSample && (
        <div className="statcard__sub">This broker has no embedded sample.</div>
      )}

      {parse && parse.altbestandCandidates.length > 0 && (
        <div className="stack">
          <label className="field-label">Pre-2011 Altbestand (exempt — §124b Z 185 EStG)</label>
          <div className="chips">
            {parse.altbestandCandidates.map((c) => {
              const on = state.excludedIsins.includes(c.isin);
              return (
                <button key={c.isin} className={`chip ${on ? "active" : ""}`} onClick={() => toggleIsin(c.isin)}>
                  {c.label}
                </button>
              );
            })}
          </div>
          {state.excludedIsins.length > 0 && (
            <>
              <div className="statcard__sub">Altbestand quantity per ISIN (leave 0 to treat all units as exempt):</div>
              <div className="grid grid--3">
                {state.excludedIsins.map((isin) => (
                  <div className="stack" key={isin}>
                    <label className="field-label">{isin}</label>
                    <input
                      className="input mono"
                      type="number"
                      min={0}
                      step={1}
                      value={state.altQuantities[isin] ?? 0}
                      onChange={(e) =>
                        set({ altQuantities: { ...state.altQuantities, [isin]: Math.max(0, Number(e.target.value) || 0) } })
                      }
                    />
                  </div>
                ))}
              </div>
            </>
          )}
        </div>
      )}
    </Card>
  );
}
