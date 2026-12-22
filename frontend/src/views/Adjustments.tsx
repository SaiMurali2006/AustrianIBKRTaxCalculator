import { AmountInput, Card, Toggle } from "../components/primitives";
import { isoDate } from "../api/amounts";
import type { CalcResult, ParseResult } from "../api/client";
import type { ControlsState } from "./Controls";

/** Facts only the person can supply. Rendered when the statement raises the question. */
export function Adjustments({
  parse,
  result,
  state,
  set,
}: {
  parse: ParseResult;
  result: CalcResult | null;
  state: ControlsState;
  set: (patch: Partial<ControlsState>) => void;
}) {
  const symbols = new Map<string, { symbol: string; missing: number }>();
  Object.entries(state.openings).forEach(([key, o]) => symbols.set(key, { symbol: o.symbol, missing: o.missing }));
  result?.missing_basis.forEach((m) => {
    const key = m.isin || m.symbol;
    const known = state.openings[key]?.missing ?? 0;
    symbols.set(key, { symbol: m.symbol, missing: Math.max(known, m.quantity) });
  });
  if (parse.splits.length === 0 && symbols.size === 0 && !parse.hasLending) return null;

  return (
    <Card className="stack">
      <span className="eyebrow">Your input needed</span>

      {parse.splits.map((s) => {
        const id = `${s.isin}|${s.date}`;
        return (
          <Toggle key={id} checked={state.confirmedSplits.includes(id)}
            label={`Confirm split: ${s.symbol}, ${s.ratio >= 1 ? `1 share became ${s.ratio}` : `${Math.round(1 / s.ratio)} shares became 1`} on ${isoDate(s.date)}`}
            onChange={(on) => set({ confirmedSplits: on ? [...state.confirmedSplits, id] : state.confirmedSplits.filter((x) => x !== id) })} />
        );
      })}

      {parse.hasLending && (
        <Toggle label="Count lending income in KZ 857" checked={state.lendingToTariff} onChange={(v) => set({ lendingToTariff: v })}
          tip="Payments in lieu and stock-lending fees are tariff income unless the borrower is a bank (§27a Abs. 2 Z 5 EStG)." />
      )}

      {symbols.size > 0 && (
        <>
          <div className="statcard__sub">
            These shares were bought before your uploaded statements. Uploading the earlier years is best. Otherwise enter
            what you held at the start and your average cost.
          </div>
          {[...symbols].map(([key, { symbol, missing }]) => {
            const o = state.openings[key] ?? { symbol, missing, quantity: null, avgCostEur: null };
            const patch = (p: Partial<typeof o>) => set({ openings: { ...state.openings, [key]: { ...o, missing, ...p } } });
            return (
              <div className="toolbar" key={key} style={{ margin: 0 }}>
                <div className="grow"><strong>{symbol}</strong><div className="statcard__sub">{missing.toLocaleString("en-US")} shares without a purchase</div></div>
                <div>
                  <span className="field-label">Shares held</span>
                  <AmountInput kind="exact" placeholder="0" label={`Opening shares of ${symbol}`} value={o.quantity} onChange={(v) => patch({ quantity: v })} />
                </div>
                <div>
                  <span className="field-label">Average cost, EUR per share</span>
                  <AmountInput kind="exact" label={`Average cost of ${symbol} in EUR`} value={o.avgCostEur} onChange={(v) => patch({ avgCostEur: v })} />
                </div>
              </div>
            );
          })}
        </>
      )}
    </Card>
  );
}
