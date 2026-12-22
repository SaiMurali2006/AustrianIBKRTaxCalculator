import { Button, DataTable, EmptyState, Notice } from "../components/primitives";
import { IconAudit, IconDownload } from "../components/icons";
import { exportUrl, type CalcResult } from "../api/client";

function Section({
  title,
  caption,
  columns,
  rows,
  emptyText,
  download,
}: {
  title: string;
  caption: string;
  columns: string[];
  rows: CalcResult["audit"];
  emptyText: string;
  download?: { kind: "audit" | "manual"; calcKey: string; label: string };
}) {
  return (
    <div style={{ marginBottom: 24 }}>
      <h2 className="page-title" style={{ fontSize: "1.125rem" }}>{title}</h2>
      <p className="subtitle" style={{ marginBottom: 10 }}>{caption}</p>
      {rows.length === 0 ? (
        <Notice kind="ok">{emptyText}</Notice>
      ) : (
        <>
          <DataTable columns={columns} rows={rows} />
          {download && (
            <div style={{ marginTop: 10 }}>
              <a href={exportUrl(download.kind, download.calcKey)}>
                <Button><IconDownload size={15} />{download.label}</Button>
              </a>
            </div>
          )}
        </>
      )}
    </div>
  );
}

export function AuditTrail({ result }: { result: CalcResult }) {
  if (result.audit.length === 0 && result.manual_processing.length === 0) {
    return (
      <div className="view">
        <EmptyState
          icon={<IconAudit size={28} />}
          title="No taxable rows"
          body="No taxable trade or cash-income rows were found in the uploaded statement."
        />
      </div>
    );
  }
  return (
    <div className="view">
      <span className="eyebrow">Paper trail</span>
      <h1 className="page-title">Detailed Audit Trail</h1>
      <p className="subtitle">
        Trade-level EUR conversion, ECB FX source, cost-basis evolution, and realized P/L per line. Each row shows its
        assigned E1kv Kennzahl.
      </p>
      <div style={{ marginTop: 16 }}>
        <Section
          title="Transaction Audit"
          caption="Every parsed taxable line with its EUR conversion and Kennzahl."
          columns={result.audit_columns}
          rows={result.audit}
          emptyText="No taxable trade or cash income rows found."
          download={{ kind: "audit", calcKey: result.calcKey, label: "Download Transaction Audit CSV" }}
        />
        <Section
          title="Manual Queue"
          caption="Trades the engine does not calculate: mutual funds, futures, bonds, warrants, certificates and currency trades. Handle them by hand; they are missing from every figure."
          columns={result.manual_columns}
          rows={result.manual_processing}
          emptyText="Every trade was calculated."
          download={{ kind: "manual", calcKey: result.calcKey, label: "Download Manual Processing CSV" }}
        />
        <Section
          title="Payment in Lieu (PIL) Queue"
          caption="Substitute payments and lending fees are not dividends. They are tariff income unless the borrower is a bank (§27a Abs. 2 Z 5 EStG). Switch on “Count lending income in KZ 857” to include them."
          columns={result.pil_columns}
          rows={result.pil_payments}
          emptyText="No PIL rows detected."
        />
        <Section
          title="Corporate Actions Queue"
          caption="Splits change the cost basis only after you confirm them. Spin-offs, mergers and rights issues need manual handling."
          columns={result.corporate_columns}
          rows={result.corporate_actions}
          emptyText="No corporate actions detected."
        />
        <Section
          title="Corrections for Earlier Years"
          caption="Booked in this statement but dated in an earlier year, for example a refund of last year's withholding tax. They change that year's return, not this one."
          columns={result.prior_year_columns}
          rows={result.prior_year_adjustments}
          emptyText="No corrections for earlier years."
        />
      </div>
    </div>
  );
}
