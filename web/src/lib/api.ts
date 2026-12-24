/**
 * API contract for the HG Trading Bot web app.
 *
 * This layer is the single seam between the UI and any backend. Today it
 * returns mock data so the app is fully functional standalone. When the
 * bot's HTTP state API (`/api/state`, `/api/positions`) or Supabase tables
 * are available, each function maps to a real `fetch` against those
 * endpoints — the function signatures and return types stay the same, so
 * the UI does not change.
 *
 * Guardrails:
 *   - `triggerTraining` is rate-limited and requires an auth token stub.
 *   - All simulated/backtest metrics carry `simulated: true` so the UI can
 *     label them "non-verified" until backed by broker execution.
 */

import type {
  AssetId,
  Evaluation,
  PerformanceSummary,
  TimeWindow,
  Trade,
  TradeKpis,
  TrainingCounters,
  TrainingObjective,
  TrainingResponse,
  TrainingRun,
  TradesResponse,
  AccuracyBar,
} from './types';

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const EXCLUDED_ASSET: AssetId = 'all';

function inWindow(iso: string, window: TimeWindow): boolean {
  const now = Date.now();
  const then = new Date(iso).getTime();
  const day = 86_400_000;
  const spans: Record<TimeWindow, number> = {
    '1D': day,
    '1W': 7 * day,
    '1M': 30 * day,
    ALL: Infinity,
  };
  return now - then <= spans[window];
}

function sliceByAsset(trades: Trade[], asset: AssetId): Trade[] {
  if (asset === EXCLUDED_ASSET) return trades;
  return trades.filter((t) => t.asset === asset);
}

function computeKpis(trades: Trade[], window: TimeWindow): TradeKpis {
  const closed = trades.filter((t) => t.exitPrice !== null);
  const windowed = closed.filter((t) =>
    t.closedAt ? inWindow(t.closedAt, window) : false,
  );
  const netPnl = windowed.reduce((sum, t) => sum + t.realizedPnl, 0);
  const wins = windowed.filter((t) => t.realizedPnl > 0).length;
  const winRate = windowed.length ? (wins / windowed.length) * 100 : 0;
  return {
    netPnl,
    winRate,
    tradeCount: windowed.length,
  };
}

// ---------------------------------------------------------------------------
// Mock data
// ---------------------------------------------------------------------------

function makeTrades(): Trade[] {
  const now = Date.now();
  const day = 86_400_000;
  const iso = (offsetDays: number) =>
    new Date(now - offsetDays * day).toISOString();
  return [
    {
      id: 't-001', asset: 'gold', side: 'buy', lots: 0.5, source: 'bot',
      entryPrice: 2341.2, exitPrice: 2368.4, realizedPnl: 136.0,
      openedAt: iso(1), closedAt: iso(0.6), verified: true,
    },
    {
      id: 't-002', asset: 'gold', side: 'sell', lots: 0.4, source: 'bot',
      entryPrice: 2370.0, exitPrice: 2352.1, realizedPnl: 71.6,
      openedAt: iso(2), closedAt: iso(1.5), verified: true,
    },
    {
      id: 't-003', asset: 'eur', side: 'buy', lots: 1.2, source: 'bot',
      entryPrice: 1.0842, exitPrice: 1.0891, realizedPnl: 58.8,
      openedAt: iso(3), closedAt: iso(2), verified: true,
    },
    {
      id: 't-004', asset: 'btc', side: 'buy', lots: 0.08, source: 'manual',
      entryPrice: 64200, exitPrice: 65980, realizedPnl: 1424.0,
      openedAt: iso(4), closedAt: iso(3), verified: true,
    },
    {
      id: 't-005', asset: 'gold', side: 'buy', lots: 0.3, source: 'bot',
      entryPrice: 2310.0, exitPrice: 2295.3, realizedPnl: -44.1,
      openedAt: iso(5), closedAt: iso(4), verified: true,
    },
    {
      id: 't-006', asset: 'btc', side: 'sell', lots: 0.05, source: 'bot',
      entryPrice: 66100, exitPrice: 64800, realizedPnl: 650.0,
      openedAt: iso(6), closedAt: iso(5), verified: true,
    },
    {
      id: 't-007', asset: 'eur', side: 'sell', lots: 0.9, source: 'manual',
      entryPrice: 1.0901, exitPrice: 1.0833, realizedPnl: 61.2,
      openedAt: iso(7), closedAt: iso(6), verified: true,
    },
    {
      id: 't-008', asset: 'gold', side: 'buy', lots: 0.25, source: 'bot',
      entryPrice: 2288.0, exitPrice: null, realizedPnl: 0,
      openedAt: iso(0.2), closedAt: null, verified: true,
    },
  ];
}

const MOCK_TRADES = makeTrades();

const MOCK_RUN: TrainingRun = {
  id: 'run-2026-12',
  objective: 'balanced',
  verdict: 'cooldown',
  accuracy: 0.58,
  breakeven: 0.55,
  simulated: true,
  startedAt: new Date(Date.now() - 6 * 86_400_000).toISOString(),
  finishedAt: new Date(Date.now() - 2 * 86_400_000).toISOString(),
  pausedAt: new Date(Date.now() - 1 * 86_400_000).toISOString(),
};

const MOCK_BARS: AccuracyBar[] = [
  { id: 'm-ma', label: 'MA Analyst', accuracy: 0.61, breakeven: 0.55, simulated: true },
  { id: 'm-mom', label: 'Momentum', accuracy: 0.57, breakeven: 0.55, simulated: true },
  { id: 'm-vol', label: 'Volatility', accuracy: 0.54, breakeven: 0.55, simulated: true },
  { id: 'm-sent', label: 'Sentiment', accuracy: 0.63, breakeven: 0.55, simulated: true },
];

const MOCK_COUNTERS: TrainingCounters = {
  learnedHours: 142,
  pendingOutcomeHours: 38,
  includedUserTrades: 27,
};

const MOCK_PERFORMANCE: PerformanceSummary = {
  totalReturnPct: 12.4,
  winRate: 62.5,
  tradeCount: 48,
  maxDrawdownPct: -8.1,
  simulated: true,
};

const MOCK_EVALUATIONS: Evaluation[] = [
  {
    id: 'ev-1', runId: 'run-2026-12', objective: 'balanced',
    accuracy: 0.58, breakeven: 0.55, returnPct: 9.2,
    simulated: true, evaluatedAt: MOCK_RUN.finishedAt ?? MOCK_RUN.startedAt,
  },
  {
    id: 'ev-2', runId: 'run-2026-12', objective: 'high_accuracy',
    accuracy: 0.66, breakeven: 0.55, returnPct: 7.1,
    simulated: true, evaluatedAt: MOCK_RUN.finishedAt ?? MOCK_RUN.startedAt,
  },
];

// ---------------------------------------------------------------------------
// Mock API (stubbed endpoints)
// ---------------------------------------------------------------------------

function delay<T>(value: T, ms = 120): Promise<T> {
  return new Promise((resolve) => setTimeout(() => resolve(value), ms));
}

/**
 * Fetch trades filtered by asset + time window, with derived KPIs.
 *
 * Backend mapping: GET the bot's `/api/positions` + Supabase `trades` table,
 * normalize each row into `Trade`, then aggregate here.
 */
export function fetchTrades(
  asset: AssetId,
  window: TimeWindow,
): Promise<TradesResponse> {
  const sliced = sliceByAsset(MOCK_TRADES, asset);
  return delay({ trades: sliced, kpis: computeKpis(sliced, window) });
}

/**
 * Fetch the current training run, accuracy bars and counters.
 *
 * Backend mapping: Supabase `training_runs` + `evaluations` tables.
 */
export function fetchTraining(): Promise<TrainingResponse> {
  return delay({
    run: MOCK_RUN,
    bars: MOCK_BARS,
    counters: MOCK_COUNTERS,
  });
}

/**
 * Fetch the performance summary for the Performance sub-tab.
 */
export function fetchPerformance(): Promise<PerformanceSummary> {
  return delay(MOCK_PERFORMANCE);
}

/**
 * Fetch recent evaluations (used by the Training sub-tab history).
 */
export function fetchEvaluations(): Promise<Evaluation[]> {
  return delay(MOCK_EVALUATIONS);
}

// ---------------------------------------------------------------------------
// Training trigger — guarded (auth + rate-limit)
// ---------------------------------------------------------------------------

/** Auth token stub. Real deployment injects this from a session/cookie. */
const TRAINING_TOKEN = 'dev-training-token';

interface TriggerResult {
  ok: boolean;
  message: string;
  run?: TrainingRun;
}

/** Timestamps of the last successful trigger (in-memory rate limit). */
const lastTriggerAt: Record<string, number> = {};
const TRIGGER_COOLDOWN_MS = 30_000;

/**
 * Trigger a new training run for the given objective.
 *
 * Guardrails:
 *   - Requires a valid auth token (rejects otherwise).
 *   - Enforces a cooldown between triggers per objective (rate limiting).
 *   - Returns the newly-started run; the run is `simulated` until the
 *     bot reports broker-verified results.
 *
 * Backend mapping: POST to the bot's control API, which starts a training
 * pass. The 30s cooldown is a client-side guard; the server enforces its own.
 */
export async function triggerTraining(
  objective: TrainingObjective,
  token: string,
): Promise<TriggerResult> {
  if (token !== TRAINING_TOKEN) {
    return { ok: false, message: 'غير مصرّح — التحقق من الهوية فشل.' };
  }
  const now = Date.now();
  const last = lastTriggerAt[objective] ?? 0;
  if (now - last < TRIGGER_COOLDOWN_MS) {
    const wait = Math.ceil((TRIGGER_COOLDOWN_MS - (now - last)) / 1000);
    return {
      ok: false,
      message: `تأخير — الانتظار ${wait} ثانية قبل إعادة المحاولة.`,
    };
  }
  lastTriggerAt[objective] = now;
  const run: TrainingRun = {
    id: `run-${Math.random().toString(36).slice(2, 10)}`,
    objective,
    verdict: 'running',
    accuracy: MOCK_RUN.accuracy,
    breakeven: MOCK_RUN.breakeven,
    simulated: true,
    startedAt: new Date(now).toISOString(),
    finishedAt: null,
    pausedAt: null,
  };
  await delay(null, 250);
  return { ok: true, message: 'بدأ تدريب الفريق.', run };
}
