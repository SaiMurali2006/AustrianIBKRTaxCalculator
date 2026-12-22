// Amount parsing for Austrian and English notation. A misread separator is a factor-1000 tax
// error, so every field shows the parsed value back after leaving it.

export type AmountKind = "money" | "exact";

/** "1.234,56" and "1,234.56" → 1234.56. A lone separator followed by exactly three digits groups
 *  thousands in money fields; in "exact" fields (per-share values, quantities) it is a decimal. */
export function parseAmount(text: string, kind: AmountKind): number | null {
  const t = text.replace(/[\s\u00a0'€]/g, "").replace(/^EUR/i, "").replace(/^\u2212/, "-");
  if (!/^-?[\d.,]*\d[\d.,]*$/.test(t)) return null;
  const dot = t.lastIndexOf(".");
  const comma = t.lastIndexOf(",");
  let decimal = "";
  if (dot >= 0 && comma >= 0) {
    decimal = dot > comma ? "." : ",";
  } else if (dot >= 0 || comma >= 0) {
    const sep = dot >= 0 ? "." : ",";
    const parts = t.split(sep);
    const grouped = parts.length > 2 || (kind === "money" && parts[1].length === 3 && !/^-?0$/.test(parts[0]));
    if (parts.length > 2 && parts.slice(1).some((p) => p.length !== 3)) return null;
    decimal = grouped ? "" : sep;
  }
  if (decimal && t.split(decimal).length > 2) return null;
  const plain = decimal
    ? t.split(decimal === "." ? "," : ".").join("").replace(decimal, ".")
    : t.replace(/[.,]/g, "");
  const value = Number(plain);
  return Number.isFinite(value) ? value : null;
}

export function formatAmount(value: number, kind: AmountKind): string {
  return value.toLocaleString("en-US", {
    minimumFractionDigits: kind === "money" ? 2 : 0,
    maximumFractionDigits: kind === "money" ? 2 : 6,
  });
}

/** FinanzOnline expects "1234,56". */
export function formOnlineAmount(value: number): string {
  return value.toFixed(2).replace(".", ",");
}

export function isoDate(raw: string): string {
  return /^\d{8}/.test(raw) ? `${raw.slice(0, 4)}-${raw.slice(4, 6)}-${raw.slice(6, 8)}` : raw;
}
