/** Illustrative market data used until a candle feed is connected.
 * These numbers are not quotes and must never be used to place an order.
 */
import type { AssetId } from './types';

export type MarketId = Exclude<AssetId, 'all'>;
export type ChartInterval = '1m' | '5m' | '15m' | '1h' | '4h' | '1d';

export interface Market {
  id: MarketId;
  name: string;
  english: string;
  symbol: string;
  unit: string;
  price: number;
  change: number;
  decimals: number;
  step: number;
}

export const MARKETS: Market[] = [
  { id: 'gold', name: 'الذهب', english: 'Gold', symbol: 'XAUUSDT', unit: 'XAU', price: 2652.47, change: 0.64, decimals: 2, step: 0.01 },
  { id: 'eur', name: 'اليورو', english: 'Euro', symbol: 'EURUSDT', unit: 'EUR', price: 1.08542, change: 0.32, decimals: 5, step: 10 },
  { id: 'btc', name: 'البيتكوين', english: 'Bitcoin', symbol: 'BTCUSDT', unit: 'BTC', price: 49757.81, change: 6.13, decimals: 2, step: 0.001 },
];

export function marketFor(asset: AssetId): Market {
  return MARKETS.find((market) => market.id === asset) ?? MARKETS[2];
}

export function formatMarketPrice(value: number, decimals: number): string {
  return value.toLocaleString('en-US', { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
}

export interface Candle {
  /** Candle opening time in milliseconds, when supplied by the bot. */
  timestamp?: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

// Deterministic pseudo-noise keeps the example chart stable between renders.
function noise(index: number, seed: number): number {
  // Integer hashing is identical in Node and the browser (Math.sin can differ
  // slightly between runtimes and cause SVG hydration mismatches).
  let value = Math.imul(index + 1, 0x45d9f3b) ^ Math.imul(seed + 1, 0x119de1f3);
  value = Math.imul(value ^ (value >>> 16), 0x45d9f3b);
  return ((value ^ (value >>> 16)) >>> 0) / 0xffffffff * 2 - 1;
}

/** Generate a reproducible sample series; it is deliberately not a market feed. */
export function exampleCandles(market: Market, interval: ChartInterval): Candle[] {
  const seeds: Record<ChartInterval, number> = { '1m': 0, '5m': 1, '15m': 2, '1h': 3, '4h': 4, '1d': 5 };
  const seed = seeds[interval] + (market.id === 'gold' ? 6 : market.id === 'eur' ? 12 : 0);
  const anchors = [0.925, 0.914, 0.929, 0.922, 0.941, 0.936, 0.955, 0.948, 0.964, 0.957, 0.973, 0.970, 0.989, 0.982, 0.997, 1];
  const count = 96;
  const closes = Array.from({ length: count }, (_, i) => {
    const position = (i / (count - 1)) * (anchors.length - 1);
    const left = Math.floor(position);
    const fraction = position - left;
    const base = anchors[left] + ((anchors[Math.min(left + 1, anchors.length - 1)] - anchors[left]) * fraction);
    const wave = [0, 0.8, 0.3, -0.7, -0.6, 0.4, 0.9, 0.1, -0.8, -0.4, 0.6, 0.7][(i + seed) % 12];
    const movement = wave * 0.0028 + noise(i, seed) * 0.0027;
    return market.price * (i === count - 1 ? 1 : base + movement);
  });
  return closes.map((close, i) => {
    const open = i === 0 ? close * 0.998 : closes[i - 1] + market.price * noise(i + 4, seed) * 0.001;
    const wick = market.price * (0.0012 + Math.abs(noise(i + 12, seed)) * 0.003);
    return {
      open,
      close,
      high: Math.max(open, close) + wick,
      low: Math.min(open, close) - wick * (0.7 + Math.abs(noise(i, seed + 4)) * 0.5),
      volume: 25 + Math.abs(noise(i + 7, seed)) * 68 + (i > 70 ? 15 : 0),
    };
  });
}

export function movingAverage(candles: Candle[], period: number): Array<number | null> {
  return candles.map((_, i) => {
    if (i < period - 1) return null;
    return candles.slice(i - period + 1, i + 1).reduce((sum, candle) => sum + candle.close, 0) / period;
  });
}

export function calculateRsi(candles: Candle[], period = 14): number | null {
  if (candles.length <= period) return null;
  let gains = 0;
  let losses = 0;
  for (let i = candles.length - period; i < candles.length; i++) {
    const delta = candles[i].close - candles[i - 1].close;
    gains += Math.max(delta, 0);
    losses += Math.max(-delta, 0);
  }
  if (losses === 0) return gains === 0 ? 50 : 100;
  return 100 - 100 / (1 + gains / losses);
}

export function summarizeCandles(candles: Candle[]) {
  const close = candles[candles.length - 1]?.close ?? 0;
  const fast = movingAverage(candles, 9).at(-1) ?? close;
  const slow = movingAverage(candles, 21).at(-1) ?? close;
  const rsi = calculateRsi(candles) ?? 50;
  const recent = candles.slice(-20);
  const support = recent.length ? Math.min(...recent.map((c) => c.low)) : 0;
  const resistance = recent.length ? Math.max(...recent.map((c) => c.high)) : 0;
  const indicators = [fast > slow, close > fast, rsi >= 50];
  const bullish = indicators.filter(Boolean).length;
  return { close, fast, slow, rsi, support, resistance, bullish, total: indicators.length, rising: bullish >= 2 };
}
