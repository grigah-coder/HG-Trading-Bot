/** Read-only data access. Demonstration data is never presented as bot data. */
import type {
  AssetId, Trade, TradeKpis, TimeWindow, TrainingRun, AccuracyBar,
  TrainingCounters, PerformanceSummary, Evaluation, TradesResponse,
} from './types';
import { isSupabaseConfigured, supabaseSelect } from './supabase';
import type { Candle, ChartInterval } from './market';

function symbolToAsset(symbol: string): Exclude<AssetId, 'all'> | null {
  const value = symbol.toUpperCase();
  if (value.includes('XAU') || value.includes('GOLD') || value.includes('PAXG')) return 'gold';
  if (value.includes('BTC')) return 'btc';
  if (value.includes('EUR')) return 'eur';
  return null;
}

function mapSupabaseTrade(row: Record<string, unknown>): Trade | null {
  const asset = symbolToAsset(String(row.symbol ?? ''));
  if (!asset) return null;
  // Newer bot versions publish the broker event time; older rows only have
  // a publication time and remain explicitly described as such in the UI.
  const createdAt = String(row.event_time ?? row.created_at ?? row.createdAt ?? '');
  const realized = row.realized_pl == null ? null : Number(row.realized_pl);
  const quantity = Number(row.qty ?? row.lots ?? 0);
  const price = Number(row.price ?? 0);
  const rawSide = String(row.side ?? '').toLowerCase();
  // Income-history rows may contain a placeholder side and zero price/qty;
  // do not present them as a buy or sell fill.
  const side = quantity > 0 && price > 0 && ['buy', 'sell'].includes(rawSide) ? rawSide as Trade['side'] : null;
  return {
    id: String(row.id ?? `${asset}-${createdAt}`),
    asset,
    side,
    lots: Number.isFinite(quantity) ? quantity : 0,
    source: 'bot',
    // The publisher emits individual income records, not paired trades.
    entryPrice: Number.isFinite(price) ? price : 0,
    exitPrice: null,
    realizedPnl: realized !== null && Number.isFinite(realized) ? realized : 0,
    openedAt: createdAt,
    // A Binance income event is not a paired entry/exit trade.
    closedAt: null,
    reason: String(row.reason ?? ''),
    verified: true,
  };
}

function demoTrades(): Trade[] {
  const now = Date.now();
  const samples: Array<Omit<Trade, 'openedAt' | 'closedAt'>> = [
    { id: 'demo-1', asset: 'btc', side: 'buy', lots: 0.004, source: 'bot', entryPrice: 48680, exitPrice: 49340, realizedPnl: 2.64, verified: false },
    { id: 'demo-2', asset: 'gold', side: 'sell', lots: 0.1, source: 'bot', entryPrice: 2655, exitPrice: 2651, realizedPnl: 0.4, verified: false },
    { id: 'demo-3', asset: 'btc', side: 'sell', lots: 0.002, source: 'bot', entryPrice: 49420, exitPrice: 49620, realizedPnl: -0.4, verified: false },
    { id: 'demo-4', asset: 'eur', side: 'buy', lots: 100, source: 'bot', entryPrice: 1.0832, exitPrice: 1.0854, realizedPnl: 0.22, verified: false },
  ];
  return samples.map((sample, index) => ({
    ...sample,
    openedAt: new Date(now - (index + 1) * 3 * 60 * 60 * 1000).toISOString(),
    closedAt: new Date(now - (index + 1) * 2 * 60 * 60 * 1000).toISOString(),
  }));
}

const WINDOW_DAYS: Partial<Record<TimeWindow, number>> = { '1D': 1, '1W': 7, '1M': 30 };
function inWindow(dateIso: string, window: TimeWindow): boolean {
  const time = Date.parse(dateIso);
  if (!Number.isFinite(time) || time > Date.now()) return false;
  if (window === 'ALL') return true;
  return Date.now() - time <= (WINDOW_DAYS[window] ?? 0) * 86400000;
}

export function computeKpis(trades: Trade[]): TradeKpis {
  const verifiedRows = trades.filter((trade) => trade.verified);
  const closedDemoTrades = trades.filter((trade) =>
    !trade.verified
    && trade.closedAt !== null
    && trade.exitPrice !== null
    && trade.side !== null
    && trade.lots > 0
  );
  const pnlEventTypes = new Set([
    'REALIZED_PNL',
    'COMMISSION',
    'FUNDING_FEE',
    'SPECIAL_FUNDING_FEE',
    'INSURANCE_CLEAR',
    'DELIVERED_SETTELMENT',
    'COMMISSION_REBATE',
  ]);
  const netPnl = verifiedRows.length
    ? verifiedRows
      .filter((trade) => pnlEventTypes.has(String(trade.reason ?? '').toUpperCase()))
      .reduce((sum, trade) => sum + trade.realizedPnl, 0)
    : closedDemoTrades.reduce((sum, trade) => sum + trade.realizedPnl, 0);
  return {
    netPnl,
    winRate: verifiedRows.length || !closedDemoTrades.length
      ? null
      : (closedDemoTrades.filter((trade) => trade.realizedPnl > 0).length / closedDemoTrades.length) * 100,
    // For live data this is the number of income records, not completed trades.
    tradeCount: trades.length,
  };
}

export async function fetchTrades(asset: AssetId, window: TimeWindow): Promise<TradesResponse> {
  let trades: Trade[];
  let source: TradesResponse['source'];
  if (!isSupabaseConfigured()) {
    trades = demoTrades();
    source = 'demo';
  } else {
    const rows = await supabaseSelect<Record<string, unknown>>('trades', 'created_at', true);
    source = rows === null ? 'unavailable' : 'live';
    trades = (rows ?? []).map(mapSupabaseTrade).filter((trade): trade is Trade => trade !== null);
  }
  const filtered = trades.filter((trade) => (asset === 'all' || trade.asset === asset) && inWindow(trade.closedAt ?? trade.openedAt, window));
  return { trades: filtered, kpis: computeKpis(filtered), source };
}

/** Training is not connected yet. These values are explicitly illustrative. */
export async function fetchTraining(): Promise<{ run: TrainingRun; bars: AccuracyBar[]; counters: TrainingCounters }> {
  return {
    run: { id: 'example', objective: 'balanced', verdict: 'stale', accuracy: 0.52, breakeven: 0.5, simulated: true, startedAt: '', finishedAt: null, pausedAt: null },
    bars: [
      { id: 'entry', label: 'توقيت الدخول', accuracy: 0.52, breakeven: 0.5, simulated: true },
      { id: 'risk', label: 'إدارة المخاطر', accuracy: 0.55, breakeven: 0.5, simulated: true },
      { id: 'exit', label: 'إشارة الخروج', accuracy: 0.48, breakeven: 0.5, simulated: true },
    ],
    counters: { learnedHours: 0, pendingOutcomeHours: 0, includedUserTrades: 0 },
  };
}

export async function fetchPerformance(): Promise<PerformanceSummary> {
  const { trades, source } = await fetchTrades('all', 'ALL');
  const kpis = computeKpis(trades);
  // A starting equity/time series is not published: return and drawdown cannot
  // be computed honestly from individual realized fills alone.
  return { totalReturnPct: null, maxDrawdownPct: null, winRate: source === 'unavailable' ? null : kpis.winRate, tradeCount: source === 'unavailable' ? null : kpis.tradeCount, simulated: source === 'demo', source };
}

export async function fetchEvaluations(): Promise<Evaluation[]> { return []; }

export async function triggerTraining(): Promise<{ ok: boolean; message: string }> {
  return { ok: false, message: 'التدريب غير متصل بعد. لم يتم إرسال أي طلب إلى البوت.' };
}

export interface BotState {
  running: boolean;
  mode: string;
  broker: string;
  equity: number | null;
  balance: number | null;
  freeMargin: number | null;
  openPositions: number;
  circuitBreaker: boolean;
  dataStale: boolean;
  lastIteration: number;
  lastSignal: string;
  lastDecision: string;
  updatedAt: string;
  marketData: { timeframe: ChartInterval; symbols: Record<string, Candle[]> } | null;
}

const TIMEFRAMES: Record<string, ChartInterval> = {
  // The bot runs on 1m by default (.env.example INDICATOR_TIMEFRAME=1m);
  // without this its published candles were dropped as "old data".
  '1m': '1m', '1min': '1m', '1 minute': '1m',
  '5m': '5m', '5 minutes': '5m', '15m': '15m', '15 minutes': '15m',
  '1h': '1h', '1 hour': '1h', '4h': '4h', '4 hours': '4h', '1d': '1d', '1 day': '1d',
};
const INTERVAL_MS: Record<ChartInterval, number> = { '1m': 60_000, '5m': 300_000, '15m': 900_000, '1h': 3_600_000, '4h': 14_400_000, '1d': 86_400_000 };
function object(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null;
}

/** Validate optional bot-published closed candles before displaying them. */
export function parseMarketData(raw: unknown, snapshotTime: number): BotState['marketData'] {
  const container = object(object(raw)?.market_bars);
  const timeframe = TIMEFRAMES[String(container?.timeframe ?? '').toLowerCase()];
  const source = object(container?.symbols);
  if (!timeframe || !source) return null;
  const interval = INTERVAL_MS[timeframe];
  const symbols: Record<string, Candle[]> = {};
  for (const [symbol, items] of Object.entries(source).slice(0, 10)) {
    if (!/^[A-Z0-9_-]+$/.test(symbol) || !Array.isArray(items)) continue;
    const byTime = new Map<number, Candle>();
    for (const item of items.slice(-100)) {
      const row = object(item);
      if (!row) continue;
      const timestamp = Number(row.timestamp), open = Number(row.open), high = Number(row.high), low = Number(row.low), close = Number(row.close), volume = Number(row.volume);
      if (![timestamp, open, high, low, close, volume].every(Number.isFinite) || timestamp <= 0 || Math.min(open, high, low, close) <= 0 || volume < 0) continue;
      if (high < Math.max(open, close) || low > Math.min(open, close) || low > high || timestamp + interval > snapshotTime + 5000) continue;
      byTime.set(timestamp, { timestamp, open, high, low, close, volume });
    }
    const ordered = Array.from(byTime.values()).sort((a, b) => a.timestamp! - b.timestamp!).slice(-96);
    // A missing interval would otherwise be compressed into an evenly spaced
    // chart. Keep only the latest contiguous run.
    const candles: Candle[] = [];
    for (const candle of ordered) {
      const previous = candles[candles.length - 1];
      if (previous && candle.timestamp! - previous.timestamp! !== interval) candles.length = 0;
      candles.push(candle);
    }
    const latest = candles[candles.length - 1]?.timestamp;
    if (candles.length >= 21 && latest && snapshotTime - latest <= Math.max(interval * 2, 300_000) + 60_000) symbols[symbol] = candles;
  }
  return Object.keys(symbols).length ? { timeframe, symbols } : null;
}

export interface BrokerPosition {
  symbol: string;
  asset: Exclude<AssetId, 'all'> | null;
  side: 'long' | 'short';
  quantity: number;
  entryPrice: number;
  currentPrice: number;
  unrealizedPnl: number;
}

/** Read positions only when they match a fresh, complete bot snapshot. */
export async function fetchBotPositions(state: BotState): Promise<BrokerPosition[] | null> {
  const snapshotTime = Date.parse(state.updatedAt);
  const age = Date.now() - snapshotTime;
  if (!Number.isFinite(age) || age < 0 || age > 120_000 || state.dataStale) return null;
  if (state.openPositions === 0) return [];
  if (state.openPositions < 0 || !Number.isInteger(state.openPositions)) return null;
  const rows = await supabaseSelect<Record<string, unknown>>('positions', 'updated_at', true);
  if (!rows) return null;
  const current = rows.filter((row) => {
    const time = Date.parse(String(row.updated_at ?? ''));
    return Number.isFinite(time) && time >= snapshotTime && time <= Date.now() + 5000;
  });
  if (current.length !== state.openPositions) return null;
  const positions: BrokerPosition[] = [];
  for (const row of current) {
    const symbol = String(row.symbol ?? '');
    const side = String(row.side ?? '').toLowerCase();
    if ([row.qty, row.entry_price, row.current_price, row.unrealized_pnl].some((value) => value == null)) return null;
    const quantity = Number(row.qty), entryPrice = Number(row.entry_price), currentPrice = Number(row.current_price), unrealizedPnl = Number(row.unrealized_pnl);
    if (!symbol || !['long', 'short'].includes(side) || ![quantity, entryPrice, currentPrice, unrealizedPnl].every(Number.isFinite) || quantity <= 0 || entryPrice <= 0 || currentPrice <= 0) return null;
    positions.push({ symbol, asset: symbolToAsset(symbol), side: side as 'long' | 'short', quantity, entryPrice, currentPrice, unrealizedPnl });
  }
  return positions;
}

export async function fetchBotState(): Promise<BotState | null> {
  if (!isSupabaseConfigured()) return null;
  const rows = await supabaseSelect<Record<string, unknown>>('bot_state', 'updated_at', true);
  if (!rows?.length) return null;
  const r = rows[0];
  const openPositions = Number(r.open_positions);
  const updatedAt = String(r.updated_at ?? '');
  // Incomplete snapshots are unknown, not a stopped bot with zero positions.
  if (typeof r.running !== 'boolean' || typeof r.circuit_breaker !== 'boolean' || typeof r.data_stale !== 'boolean' || r.open_positions == null || !Number.isInteger(openPositions) || openPositions < 0 || !Number.isFinite(Date.parse(updatedAt))) return null;
  const numeric = (value: unknown): number | null => {
    if (value == null || value === '') return null;
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  };
  return {
    running: r.running, mode: String(r.mode ?? ''), broker: String(r.broker ?? ''),
    equity: numeric(r.equity), balance: numeric(r.balance), freeMargin: numeric(r.free_margin),
    openPositions, circuitBreaker: r.circuit_breaker, dataStale: r.data_stale,
    lastIteration: numeric(r.last_iteration) ?? 0,
    lastSignal: String(r.last_signal ?? ''), lastDecision: String(r.last_decision ?? ''), updatedAt,
    marketData: parseMarketData(r.raw, Date.parse(updatedAt)),
  };
}
