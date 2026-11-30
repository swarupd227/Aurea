/** The chips every performance figure carries about splits, holdings left out of a month and what limits its window. */
export interface WindowDisclosures {
  split_symbols?: string[];
  left_out?: { symbol: string; start: string; end: string; reason: string }[];
  window_limited_by?: { symbol: string; edge: "start" | "end" | "inside" | "all"; months: number; no_price_at: string; first_price: string; last_price: string }[];
}

export function windowChips(d?: WindowDisclosures | null): { text: string; warn?: boolean }[] {
  const chips: { text: string; warn?: boolean }[] = [];
  if (!d) return chips;
  if (d.split_symbols?.length) chips.push({ text: `Split counted: ${d.split_symbols.join(", ")}` });
  const out = new Map<string, { symbol: string; reason: string; months: number; to: string }>();
  for (const x of d.left_out ?? []) {
    const key = `${x.symbol} ${x.reason}`;
    out.set(key, { symbol: x.symbol, reason: x.reason, months: (out.get(key)?.months ?? 0) + 1, to: x.end });
  }
  for (const x of Array.from(out.values())) {
    chips.push({ text: `Left out: ${x.symbol} · ${x.months} mo to ${x.to} · ${x.reason}`, warn: true });
  }
  for (const x of d.window_limited_by ?? []) {
    const text = x.edge === "start" ? `Window start limited: ${x.symbol} priced from ${x.first_price}`
      : x.edge === "end" ? `Window end limited: ${x.symbol} priced to ${x.last_price}`
      : x.edge === "inside" ? `${x.months} month-end(s) joined: no ${x.symbol} price`
      : `No common month-ends: ${x.symbol} ${x.first_price} to ${x.last_price}`;
    chips.push({ text, warn: true });
  }
  return chips;
}
