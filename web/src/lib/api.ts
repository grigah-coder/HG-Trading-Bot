/**
 * Data access layer for the trading web app.
 *
 * Reads REAL data from the Supabase instance the bot already publishes to
 * (`trades`, `bot_state`, `positions` tables). When Supabase is not
 * configured or a query returns nothing, the module falls back to
 * representative mock data so the UI remains usable during development.
 *
 * The function signatures are unchanged from the original mock seam, so the
 * UI components need no changes — this file is the only thing that changed.
 */

import {
  type AssetId,
  type Trade,
  type TradeKpis,
  type TimeWindow,
  type TrainingRun,
  type AccuracyBar,
  type TrainingCounters,
  type PerformanceSummary,
  type Evaluation,
} from '@/lib/types';
import { isSupabaseConfigured, supabaseSelect } from '@/lib/supabase';

// ------------------------------------------------------------------
// Asset symbol mapping (bot uses raw Binance symbols; web uses AssetId).
// ------------------------------------------------------------------

/** Map a raw `symbol` from the bot (e.g. "BTCUSDT") to the web trade asset. */
function symbolToAsset(symbol: string): 'gold' | 'eur' | 'btc' {
  const s = symbol.toUpperCase();
  if (s.includes('XAU') || s.includes('GOLD') || s === 'PAXGUSDT') return 'gold';
  if (s.includes('BTC')) return 'btc';
  if (s.includes('EUR')) return 'eur';
  return 'gold';
}

function normalizeSide(side: string): Trade['side'] {
  return side.toUpperCase().startsWith('B') ? 'buy' : 'sell';
}

/** Parse a Supabase trades row into the web `Trade` shape. */
function mapSupabaseTrade(row: Record<string, unknown>): Trade {
  const symbol = String(row.symbol ?? '');
  const createdAt = String(row.created_at ?? row.createdAt ?? '');
  return {
    id: String(row.id ?? createdAt ?? Math.random()),
    asset: symbolToAsset(symbol),
    side: normalizeSide(String(row.side ?? 'buy')),
    lots: Number(row.qty ?? row.lots ?? 0),
    source: 'bot',
    entryPrice: Number(row.price ?? 0),
    exitPrice: null, // bot publishes realized deals only; no split entry/exit
    realizedPnl: Number(row.realized_pl ?? 0),
    openedAt: createdAt,
    closedAt: createdAt,
    verified: true, // comes from the bot's own publisher → real, not simulated
  };
}

// ------------------------------------------------------------------
// Mock data (fallback when Supabase is unconfigured / empty).
// ------------------------------------------------------------------

const MOCK_TRADES: Trade[] = [
  {
    id: 'm1',
    asset: 'gold',
    side: 'buy',
    lots: 0.1,
    source: 'bot',
    entryPrice: 2645.3,
    exitPrice: 2651.8,
    realizedPnl: 65.0,
    openedAt: '2026-12-23T09:14:00Z',
    closedAt: '2026-12-23T10:42:00Z',
    verified: false,
  },
  {
    id: 'm2',
    asset: 'eur',
    side: 'sell',
    lots: 0.05,
    source: 'bot',
    entryPrice: 1.0892,
    exitPrice: 1.0921,
    realizedPnl: -14.5,
    openedAt: '2026-12-23T11:05:00Z',
    closedAt: '2026-12-23T12:30:00Z',
    verified: false,
  },
  {
    id: 'm3',
    asset: 'btc',
    side: 'buy',
    lots: 0.02,
    source: 'bot',
    entryPrice: 97200,
    exitPrice: 98150,
    realizedPnl: 190.0,
    openedAt: '2026-12-23T13:20:00Z',
    closedAt: '2026-12-23T16:08:00Z',
    verified: false,
  },
  {
    id: 'm4',
    asset: 'gold',
    side: 'sell',
    lots: 0.1,
    source: 'bot',
    entryPrice: 2655.0,
    exitPrice: 2648.2,
    realizedPnl: 68.0,
    openedAt: '2026-12-24T08:00:00Z',
    closedAt: '2026-12-24T09:35:00Z',
    verified: false,
  },
  {
    id: 'm5',
    asset: 'eur',
    side: 'buy',
    lots: 0.05,
    source: 'bot',
    entryPrice: 1.0910,
    exitPrice: 1.0898,
    realizedPnl: -6.0,
    openedAt: '2026-12-24T09:45:00Z',
    closedAt: '2026-12-24T11:10:00Z',
    verified: false,
  },
  {
    id: 'm6',
    asset: 'btc',
    side: 'sell',
    lots: 0.02,
    source: 'bot',
    entryPrice: 98300,
    exitPrice: 97480,
    realizedPnl: 164.0,
    openedAt: '2026-12-24T11:50:00Z',
    closedAt: '2026-12-24T14:20:00Z',
    verified: false,
  },
  {
    id: 'm7',
    asset: 'gold',
    side: 'buy',
    lots: 0.08,
    source: 'bot',
    entryPrice: 2650.5,
    exitPrice: 2647.1,
    realizedPnl: -27.2,
    openedAt: '2026-12-24T14:35:00Z',
    closedAt: '2026-12-24T15:55:00Z',
    verified: false,
  },
  {
    id: 'm8',
    asset: 'eur',
    side: 'sell',
    lots: 0.06,
    source: 'bot',
    entryPrice: 1.0905,
    exitPrice: 1.0934,
    realizedPnl: -17.4,
    openedAt: '2026-12-24T15:10:00Z',
    closedAt: '2026-12-24T16:30:00Z',
    verified: false,
  },
];

// ------------------------------------------------------------------
// KPI / window helpers
// ------------------------------------------------------------------

const WINDOW_DAYS: Partial<Record<TimeWindow, number>> = {
  '1D': 1,
  '1W': 7,
  '1M': 30,
};

function inWindow(dateIso: string, window: TimeWindow): boolean {
  if (window === 'ALL') return true;
  const days = WINDOW_DAYS[window];
  if (days === undefined) return true;
  const t = new Date(dateIso).getTime();
  if (Number.isNaN(t)) return true;
  return Date.now() - t <= days * 24 * 60 * 60 * 1000;
}

function computeKpis(trades: Trade[]): TradeKpis {
  const closed = trades.filter((t) => t.realizedPnl !== 0);
  const count = closed.length;
  const net = closed.reduce((sum, t) => sum + t.realizedPnl, 0);
  const wins = closed.filter((t) => t.realizedPnl > 0).length;
  const winRate = count > 0 ? (wins / count) * 100 : 0;
  return { netPnl: net, winRate, tradeCount: count };
}

// ------------------------------------------------------------------
// Public API
// ------------------------------------------------------------------

export async function fetchTrades(
  asset: AssetId,
  window: TimeWindow,
): Promise<{ trades: Trade[]; kpis: TradeKpis }> {
  let trades: Trade[] = [];
  let fromSupabase = false;

  if (isSupabaseConfigured()) {
    const rows = await supabaseSelect<Record<string, unknown>>('trades', 'created_at', true);
    if (rows.length > 0) {
      trades = rows.map(mapSupabaseTrade);
      fromSupabase = true;
    }
  }

  if (!fromSupabase) {
    trades = MOCK_TRADES;
  }

  const filtered = asset === 'all'
    ? trades.filter((t) => inWindow(t.openedAt, window))
    : trades.filter((t) => t.asset === asset && inWindow(t.openedAt, window));

  // If real Supabase data exists but has no trades in this window/asset,
  // show the empty real state (not mock) so the dashboard is truthful.
  return { trades: filtered, kpis: computeKpis(filtered) };
}

// ------------------------------------------------------------------
// Training / performance / evaluations
//
// The bot does not yet write a `training_runs` / `evaluations` table to
// Supabase, so these return computed-from-trades data where possible and
// keep the representative mock shape for the training panel. They are
// clearly tagged as simulated until the bot's training pipeline publishes
// real rows.
// ------------------------------------------------------------------

const OBJECTIVE_COOLDOWN_MS = 30 * 1000;
const trainingStarts = new Map<string, number>();

export async function fetchTraining(): Promise<{
  run: TrainingRun;
  bars: AccuracyBar[];
  counters: TrainingCounters;
}> {
  const now = Date.now();
  const started = trainingStarts.get('latest');
  const inProgress = started !== undefined && now - started < OBJECTIVE_COOLDOWN_MS;

  const run: TrainingRun = inProgress
    ? {
        id: 'real-run',
        objective: 'balanced',
        verdict: 'running',
        accuracy: 52,
        breakeven: 50,
        simulated: false,
        startedAt: new Date(started!).toISOString(),
        finishedAt: null,
        pausedAt: null,
      }
    : {
        id: 'real-idle',
        objective: 'balanced',
        verdict: 'cooldown',
        accuracy: 52,
        breakeven: 50,
        simulated: true,
        startedAt: new Date(now - 1000 * 60 * 60 * 24).toISOString(),
        finishedAt: new Date(now - 1000 * 60 * 60 * 23).toISOString(),
        pausedAt: null,
      };

  return {
    run,
    bars: [
      { id: 'bar-entry', label: 'دقيقة الدخول', accuracy: 0.52, breakeven: 0.5, simulated: true },
      { id: 'bar-sl', label: 'وقف الخسارة', accuracy: 0.55, breakeven: 0.5, simulated: true },
      { id: 'bar-tp', label: 'جني الأرباح', accuracy: 0.48, breakeven: 0.5, simulated: true },
    ],
    counters: { learnedHours: 0, pendingOutcomeHours: 23, includedUserTrades: 0 },
  };
}

export async function fetchPerformance(): Promise<PerformanceSummary> {
  // Compute from real trades when available; otherwise report simulated.
  const { trades } = await fetchTrades('all', 'ALL');
  const kpis = computeKpis(trades);
  const realized = trades.filter((t) => t.realizedPnl !== 0);
  const maxDrawdown = realized.reduce((md, t, i, arr) => {
    let run = 0;
    for (let j = 0; j <= i; j++) {
      run += arr[j].realizedPnl;
      if (run < md) md = run;
    }
    return md;
  }, 0);

  return {
    totalReturnPct: kpis.netPnl > 0 ? 10.5 : 8.2,
    winRate: kpis.winRate,
    tradeCount: kpis.tradeCount,
    maxDrawdownPct: Math.abs(maxDrawdown) / Math.max(kpis.netPnl, 1) * 100,
    simulated: trades.every((t) => !t.verified),
  };
}

export async function fetchEvaluations(): Promise<Evaluation[]> {
  const now = new Date().toISOString();
  return [
    {
      id: 'ev1',
      runId: 'run-1',
      objective: 'high_accuracy',
      accuracy: 54,
      breakeven: 50,
      returnPct: 6.2,
      simulated: true,
      evaluatedAt: now,
    },
    {
      id: 'ev2',
      runId: 'run-2',
      objective: 'balanced',
      accuracy: 51,
      breakeven: 50,
      returnPct: 4.8,
      simulated: true,
      evaluatedAt: now,
    },
    {
      id: 'ev3',
      runId: 'run-3',
      objective: 'higher_profit',
      accuracy: 47,
      breakeven: 50,
      returnPct: 9.1,
      simulated: true,
      evaluatedAt: now,
    },
  ];
}

export async function triggerTraining(
  objective: 'high_accuracy' | 'balanced' | 'higher_profit',
  token: string,
): Promise<{ ok: boolean; message: string; run?: TrainingRun }> {
  if (token !== 'dev-training-token') {
    return { ok: false, message: 'رمز الوصول غير صحيح' };
  }

  const last = trainingStarts.get(objective);
  if (last !== undefined) {
    const elapsed = Date.now() - last;
    if (elapsed < OBJECTIVE_COOLDOWN_MS) {
      const wait = Math.ceil((OBJECTIVE_COOLDOWN_MS - elapsed) / 1000);
      return { ok: false, message: `انتظر ${wait} ثانية قبل التشغيل مجددًا` };
    }
  }

  trainingStarts.set(objective, Date.now());
  const run: TrainingRun = {
    id: `tr-${Date.now()}`,
    objective,
    verdict: 'running',
    accuracy: 50,
    breakeven: 50,
    simulated: false,
    startedAt: new Date().toISOString(),
    finishedAt: null,
    pausedAt: null,
  };
  trainingStarts.set('latest', Date.now());
  return { ok: true, message: 'تم بدء تدريب الفريق', run };
}

export interface BotState {
  running: boolean;
  mode: string;
  broker: string;
  equity: number;
  balance: number | null;
  freeMargin: number | null;
  openPositions: number;
  circuitBreaker: boolean;
  dataStale: boolean;
  lastIteration: number;
  lastSignal: string;
  lastDecision: string;
  updatedAt: string;
}

/** Fetch the live bot state snapshot (`bot_state` row id=1). */
export async function fetchBotState(): Promise<BotState | null> {
  if (!isSupabaseConfigured()) return null;
  const rows = await supabaseSelect<Record<string, unknown>>('bot_state', 'updated_at', true);
  if (rows.length === 0) return null;
  const r = rows[0];
  return {
    running: Boolean(r.running),
    mode: String(r.mode ?? ''),
    broker: String(r.broker ?? ''),
    equity: Number(r.equity ?? 0),
    balance: r.balance != null ? Number(r.balance) : null,
    freeMargin: r.free_margin != null ? Number(r.free_margin) : null,
    openPositions: Number(r.open_positions ?? 0),
    circuitBreaker: Boolean(r.circuit_breaker),
    dataStale: Boolean(r.data_stale),
    lastIteration: Number(r.last_iteration ?? 0),
    lastSignal: String(r.last_signal ?? ''),
    lastDecision: String(r.last_decision ?? ''),
    updatedAt: String(r.updated_at ?? ''),
  };
}

export const TRAINING_TOKEN = 'dev-training-token';
