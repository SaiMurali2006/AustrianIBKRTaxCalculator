import { startTransition, useEffect, useMemo, useState } from "react";
import { AppShell, type NavItem } from "./components/AppShell";
import { IconSummary, IconAudit, IconForm, IconFund, IconPerf, IconPlan, IconPot, IconUpload } from "./components/icons";
import { EmptyState, Notice } from "./components/primitives";
import { Controls, type ControlsState } from "./views/Controls";
import { ExecutiveSummary } from "./views/ExecutiveSummary";
import { AuditTrail } from "./views/AuditTrail";
import { Performance } from "./views/Performance";
import { TaxPot } from "./views/TaxPot";
import { Adjustments } from "./views/Adjustments";
import { Funds, type FundDraft } from "./views/Funds";
import { Planner } from "./views/Planner";
import { Simulator, type FormValues } from "./views/Simulator";
import {
  calculate,
  getBrokers,
  parseStatement,
  type Broker,
  type CalcRequest,
  type CalcResult,
  type ParseResult,
} from "./api/client";

const NAV: NavItem[] = [
  { id: "summary", label: "Executive Summary", icon: <IconSummary size={20} /> },
  { id: "simulator", label: "E1kv Simulator", icon: <IconForm size={20} /> },
  { id: "planner", label: "Year-end Planner", icon: <IconPlan size={20} /> },
  { id: "funds", label: "ETFs & Funds", icon: <IconFund size={20} /> },
  { id: "audit", label: "Detailed Audit Trail", icon: <IconAudit size={20} /> },
  { id: "performance", label: "Performance", icon: <IconPerf size={20} /> },
  { id: "taxpot", label: "Tax Pot", icon: <IconPot size={20} /> },
];

const INITIAL: ControlsState = {
  broker: "",
  file: null,
  fileName: "",
  useSample: false,
  includeFees: false,
  excludedIsins: [],
  altQuantities: {},
  history: [],
  profile: { otherIncome: null, employee: true, otherNonwage: 0 },
  lendingToTariff: false,
  confirmedSplits: [],
  openings: {},
};

export default function App() {
  const [brokers, setBrokers] = useState<Broker[]>([]);
  const [ctrl, setCtrl] = useState<ControlsState>(INITIAL);
  const [parse, setParse] = useState<ParseResult | null>(null);
  const [result, setResult] = useState<CalcResult | null>(null);
  const [parseError, setParseError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [view, setView] = useState("summary");
  const [funds, setFunds] = useState<FundDraft[]>([]);
  const [form, setForm] = useState<FormValues>({});
  const [formYear, setFormYear] = useState(new Date().getFullYear() - 1);

  const set = (patch: Partial<ControlsState>) => setCtrl((s) => ({ ...s, ...patch }));
  const reset = () => {
    setCtrl((s) => ({ ...INITIAL, broker: s.broker, includeFees: s.includeFees, profile: s.profile }));
    setFunds([]);
  };

  useEffect(() => {
    getBrokers()
      .then((b) => {
        setBrokers(b);
        if (b.length) setCtrl((s) => ({ ...s, broker: b[0].name }));
      })
      .catch(() => setParseError("The calculation server does not answer. Start it with: uvicorn backend.main:app --port 8000"));
  }, []);

  const hasInput = ctrl.broker && (ctrl.file || ctrl.useSample);

  // Answers belong to one statement: drop them when it changes, keep them when only history is added.
  useEffect(() => {
    setCtrl((s) => ({ ...s, excludedIsins: [], altQuantities: {}, confirmedSplits: [], openings: {}, lendingToTariff: false }));
    setFunds([]);
  }, [ctrl.broker, ctrl.file, ctrl.useSample]);

  // Parse step — keyed on (broker, file, useSample, history).
  useEffect(() => {
    if (!hasInput) {
      setParse(null);
      setResult(null);
      setParseError(null);
      setBusy(false);
      return;
    }
    let cancelled = false;
    setBusy(true);
    setParseError(null);
    parseStatement(ctrl.broker, ctrl.file, ctrl.useSample, ctrl.history)
      .then((p) => !cancelled && setParse(p))
      .catch((e) => {
        if (cancelled) return;
        setParse(null);
        setResult(null);
        setParseError(e.message);
      })
      .finally(() => !cancelled && setBusy(false));
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ctrl.broker, ctrl.file, ctrl.useSample, ctrl.history]);

  const request = useMemo<CalcRequest | null>(
    () =>
      parse && {
        parseKey: parse.parseKey,
        historyKeys: parse.history.map((h) => h.key),
        includeFees: ctrl.includeFees,
        lendingToTariff: ctrl.lendingToTariff,
        excludedIsins: [...ctrl.excludedIsins].sort(),
        // 0 means "no quantity given": the engine then treats every unit as exempt and flags it.
        altbestandQuantities: Object.fromEntries(
          Object.entries(ctrl.altQuantities).filter(([isin, q]) => q > 0 && ctrl.excludedIsins.includes(isin)),
        ),
        openingPositions: Object.fromEntries(
          Object.entries(ctrl.openings).flatMap(([key, o]) =>
            o.quantity !== null && o.avgCostEur !== null ? [[key, { quantity: o.quantity, avgCostEur: o.avgCostEur }]] : [],
          ),
        ),
        splits: parse.splits
          .filter((s) => ctrl.confirmedSplits.includes(`${s.isin}|${s.date}`))
          .map(({ isin, date, ratio }) => ({ isin, date, ratio })),
        fundReports: funds.map(({ id: _id, ...report }) => report),
        profile: ctrl.profile,
      },
    [parse, ctrl.includeFees, ctrl.lendingToTariff, ctrl.excludedIsins, ctrl.altQuantities, ctrl.openings, ctrl.confirmedSplits, ctrl.profile, funds],
  );

  // Calculate step — re-fires on any calc input without re-parsing (mirrors the two-step cache).
  useEffect(() => {
    if (!request) return;
    const abort = new AbortController();
    const timer = setTimeout(() => {
      setBusy(true);
      calculate(request, abort.signal)
        .then((r) => {
          setResult(r);
          setParseError(null);
        })
        .catch((e) => e.name !== "AbortError" && setParseError(e.message))
        .finally(() => !abort.signal.aborted && setBusy(false));
    }, 150);
    return () => {
      clearTimeout(timer);
      abort.abort();
    };
  }, [request]);

  const needsStatement = view !== "simulator";

  return (
    <AppShell nav={NAV} active={view} onNavigate={(id) => startTransition(() => setView(id))}>
      {needsStatement && ctrl.useSample && parse && (
        <Notice kind="info">Showing embedded sample data — upload your own statement to calculate real results.</Notice>
      )}

      {needsStatement && (
        <div className="stack" style={{ gap: 12, marginBottom: 20 }}>
          <Controls brokers={brokers} parse={parse} state={ctrl} set={set} reset={reset} busy={busy} hasInput={!!hasInput} />
          {parse && <Adjustments parse={parse} result={result} state={ctrl} set={set} />}
        </div>
      )}

      {parseError && <Notice kind="warn">{parseError}</Notice>}

      {needsStatement && !hasInput && !parseError && (
        <EmptyState
          icon={<IconUpload size={28} />}
          title="Upload a statement to begin"
          body="Choose an IBKR Flex Query XML export or switch on the sample. The E1kv Simulator works without a statement."
        />
      )}

      {result && view === "summary" && <ExecutiveSummary result={result} includeFees={ctrl.includeFees} />}
      {view === "simulator" && (
        <Simulator values={form} setValues={setForm} year={formYear} setYear={setFormYear}
          profile={ctrl.profile} setProfile={(profile) => set({ profile })} result={result} />
      )}
      {result && request && view === "planner" && <Planner result={result} request={request} />}
      {result && parse && view === "funds" && <Funds result={result} parse={parse} reports={funds} setReports={setFunds} />}
      {result && view === "audit" && <AuditTrail result={result} />}
      {result && view === "performance" && <Performance result={result} />}
      {result && view === "taxpot" && <TaxPot result={result} />}

      {result && (
        <div className="footer">
          Austrian KeSt Engine — calculation aid only, not tax advice. Per §39 Abs 1 EStG all foreign-broker capital
          income above EUR 22 must be declared in your annual return (E1 + E1kv). Consult a qualified Austrian tax
          professional before filing.
          {busy ? " · recalculating…" : ""}
        </div>
      )}
    </AppShell>
  );
}
