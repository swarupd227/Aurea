import { getUser } from "./api";

/** The signed-in firm's books. A session from before the firm carried these reads as India, the primary market. */
export function firmCurrency(): string {
  return getUser()?.firm?.base_currency || "INR";
}
export function firmLocale(): string {
  return getUser()?.firm?.locale || "en-IN";
}
export function firmMarket(): string {
  return getUser()?.firm?.jurisdiction || "IN";
}

export function money(n: number | null | undefined, ccy?: string, digits = 0): string {
  if (n === null || n === undefined || isNaN(n as number)) return "—";
  return new Intl.NumberFormat(firmLocale(), {
    style: "currency",
    currency: ccy || firmCurrency(),
    maximumFractionDigits: digits,
  }).format(n);
}

/** Large amounts in short form: lakh and crore in India, thousands and millions elsewhere. */
export function moneyShort(n: number, ccy?: string): string {
  return new Intl.NumberFormat(firmLocale(), {
    style: "currency",
    currency: ccy || firmCurrency(),
    notation: "compact",
    maximumFractionDigits: 2,
  }).format(n);
}

export function pct(n: number | null | undefined, digits = 1): string {
  if (n === null || n === undefined || isNaN(n as number)) return "—";
  return `${(n * 100).toFixed(digits)}%`;
}

export function num(n: number, digits = 0): string {
  return new Intl.NumberFormat(firmLocale(), { maximumFractionDigits: digits }).format(n);
}

/** A quantity of units, grouped as the firm's own people write numbers. */
export function units(n: number, digits = 3): string {
  return new Intl.NumberFormat(firmLocale(), { maximumFractionDigits: digits }).format(Number(n));
}

export function titleCase(s: string): string {
  return (s || "").replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase())
    .replace(/\b(Huf|Nri|Nro|Nre|Llp|Llc)\b/g, (w) => w.toUpperCase()); // initials, not words
}

export function timeAgo(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso).getTime();
  const diff = Date.now() - d;
  const mins = Math.round(diff / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.round(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  return new Date(iso).toLocaleDateString(firmLocale());
}

export function formatDateFull(iso: string | null): string {
  if (!iso) return "";
  return new Date(iso).toLocaleString(firmLocale(), {
    day: "numeric", month: "short", year: "numeric",
    hour: "2-digit", minute: "2-digit",
  });
}

export const ASSET_COLORS: Record<string, string> = {
  equity: "#1d4663",
  fixed_income: "#5d86a3",
  cash: "#c8a35e",
  alternatives: "#7c6a9c",
  property: "#3f8a72",
  commodity: "#b9852b",
  multi_asset: "#9aa7b2",
};

/** Who a record says it was. A seeded demonstration record carries the seed's own label there ("seed: …"), which is
 * not a person and is never shown as one. */
export function who(name: string | null | undefined): string {
  if (!name) return "—";
  return name.startsWith("seed:") ? "Demonstration data" : name;
}

/** The mandate to name under a household, so a household with several does not read as the same row twice. */
export function mandateUnder(household: string | null | undefined, mandate: string | null | undefined): string | null {
  return household && mandate && mandate !== household ? mandate : null;
}
