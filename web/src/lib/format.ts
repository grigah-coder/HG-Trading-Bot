/** Formatting helpers shared across the UI. */

const ARIAL = "'Cairo', 'Segoe UI', system-ui, sans-serif";

/** Format a number with thousands separators (Arabic-locale digit grouping). */
export function formatNumber(value: number, digits = 2): string {
  return value.toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

/** Format PnL with a sign and currency-aware styling hint. */
export function formatPnl(value: number, digits = 2): string {
  const sign = value > 0 ? '+' : value < 0 ? '−' : '';
  return `${sign}${formatNumber(Math.abs(value), digits)}`;
}

/** Format a fraction (0–1) as a percentage. */
export function formatPct(fraction: number, digits = 1): string {
  return `${(fraction * 100).toFixed(digits)}%`;
}

/** Format a percentage value (already in 0–100 scale) for KPI display. */
export function formatPctValue(value: number, digits = 1): string {
  return `${value.toFixed(digits)}%`;
}

/** Format an ISO timestamp as a short Arabic date. */
export function formatDate(iso: string): string {
  const d = new Date(iso);
  return d.toLocaleDateString('ar-EG', {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
  });
}

/** Format a lot/contract quantity. */
export function formatLots(value: number): string {
  return value.toLocaleString('en-US', { maximumFractionDigits: 4 });
}

export { ARIAL };
