import { useEffect, useMemo, useState } from "react";
import { AmountInput, Button, EmptyState, eur, Notice, StatCard } from "../components/primitives";
import { IconPlan } from "../components/icons";
import { planSales, type CalcRequest, type CalcResult, type PlanSide, type Position } from "../api/client";

interface Draft {
  quantity: number | null;
  price: number | null;
}

const keyOf = (p: Position) => p.isin || p.symbol;
const money = (v: number | null) => (v === null ? "—" : v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));

export function Planner({ result, request }: { result: CalcResult; request: CalcRequest }) {
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [plan, setPlan] = useState<{ before: PlanSide; after: PlanSide } | null>(null);
  const [error, setError] = useState<string | null>(null);

  const positions = result.positions.filter((p) => p.quantity > 0 || (p.broker_quantity ?? 0) > 0);
  const losing = positions.filter((p) => (p.tax_effect_eur ?? 0) < 0);
  const patch = (p: Position, d: Partial<Draft>) =>
    setDrafts((s) => ({ ...s, [keyOf(p)]: { ...(s[keyOf(p)] ?? { quantity: null, price: p.mark_price_eur }), ...d } }));

  const body = useMemo(
    () =>
      JSON.stringify({
        ...request,
        sales: positions.flatMap((p) => {
          const d = drafts[keyOf(p)];
          return d?.quantity && d.price !== null
            ? [{ symbol: p.symbol, isin: p.isin, quantity: Math.min(d.quantity, p.quantity), priceEur: d.price }]
            : [];
        }),
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [request, drafts, result],
  );

  useEffect(() => {
    const abort = new AbortController();
    const timer = setTimeout(() => {
      planSales(JSON.parse(body), abort.signal)
        .then((p) => {
          setPlan(p);
          setError(null);
        })
        .catch((e) => e.name !== "AbortError" && setError(e.message));
    }, 180);
    return () => {
      clearTimeout(timer);
      abort.abort();
    };
  }, [body]);

  if (positions.length === 0) {
    return (
      <div className="view">
        <EmptyState icon={<IconPlan size={28} />} title="No open positions"
          body="Add the Open Positions section to your Flex Query, or upload a statement with shares you still hold." />
      </div>
    );
  }

  const change = plan ? plan.after.total_due - plan.before.total_due : 0;
  return (
    <div className="view">
      <span className="eyebrow">Before 31 December</span>
      <h1 className="page-title">Year-end Planner</h1>
      <p className="subtitle">
        Enter what you might sell this year. The engine recalculates your whole return with those sales included.
        Losses offset gains and dividends of the same year only.
      </p>

      <div className="grid grid--3" style={{ marginTop: 16 }}>
        <StatCard label="Tax now" value={plan ? eur(plan.before.total_due) : "…"} />
        <StatCard label="Tax with these sales" value={plan ? eur(plan.after.total_due) : "…"} pulseKey={plan?.after.total_due} />
        <StatCard label="Change" value={`${change > 0 ? "+" : change < 0 ? "−" : ""}${eur(Math.abs(change))}`}
          tone={change < 0 ? "pos" : change > 0 ? "neg" : undefined} pulseKey={change} />
      </div>

      {error && <Notice kind="warn">{error}</Notice>}
      {plan && plan.after.unused_loss > plan.before.unused_loss && (
        <Notice kind="warn">
          {eur(plan.after.unused_loss - plan.before.unused_loss)} of the planned losses would find nothing to offset and expire.
        </Notice>
      )}
      {result.tariff_income > 0 && result.tariff_tax === null && (
        <Notice kind="info">Option income is not priced yet. Enter your other income above; share losses do not reduce it.</Notice>
      )}

      <div className="toolbar">
        <Button disabled={losing.length === 0}
          onClick={() => setDrafts(Object.fromEntries(losing.map((p) => [keyOf(p), { quantity: p.quantity, price: p.mark_price_eur }])))}>
          Plan all sales that save tax
        </Button>
        <Button onClick={() => setDrafts({})}>Clear plan</Button>
      </div>

      <div className="table-wrap">
        <table className="data">
          <thead>
            <tr>
              <th>Holding</th>
              <th className="num">Shares</th>
              <th className="num">Average cost</th>
              <th className="num">Price</th>
              <th className="num">Unrealised</th>
              <th className="num">Tax if sold</th>
              <th>Sell shares</th>
              <th>At EUR</th>
            </tr>
          </thead>
          <tbody>
            {positions.map((p) => {
              const d = drafts[keyOf(p)];
              const unknown = p.quantity <= 0;
              return (
                <tr key={keyOf(p)}>
                  <td>{p.symbol}{p.is_fund ? " · ETF" : ""}</td>
                  <td className="num">{(unknown ? p.broker_quantity ?? 0 : p.quantity).toLocaleString("en-US", { maximumFractionDigits: 4 })}</td>
                  <td className="num">{unknown ? "unknown" : money(p.avg_cost_eur)}</td>
                  <td className="num">{money(p.mark_price_eur)}</td>
                  <td className={`num ${(p.unrealized_eur ?? 0) < 0 ? "neg" : (p.unrealized_eur ?? 0) > 0 ? "pos" : ""}`}>{money(p.unrealized_eur)}</td>
                  <td className={`num ${(p.tax_effect_eur ?? 0) < 0 ? "pos" : (p.tax_effect_eur ?? 0) > 0 ? "neg" : ""}`}>{money(p.tax_effect_eur)}</td>
                  <td>
                    <AmountInput kind="exact" placeholder="0" label={`Shares of ${p.symbol} to sell`} disabled={unknown}
                      value={d?.quantity ?? null} onChange={(v) => patch(p, { quantity: v === null ? null : Math.min(v, p.quantity) })} />
                  </td>
                  <td>
                    <AmountInput kind="exact" label={`Sale price of ${p.symbol} in EUR`} disabled={unknown}
                      value={d ? d.price : p.mark_price_eur} onChange={(v) => patch(p, { price: v })} />
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <Notice kind="info">
        "Tax if sold" is for each holding on its own at the statement's closing price; combined sales are in the cards
        above. Buying the same share back lowers its average cost, so part of the saving returns as tax later. Leave a
        few days for settlement before year-end.
      </Notice>
    </div>
  );
}
