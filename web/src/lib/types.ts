/**
 * Domain schemas for the HG Trading Bot web app.
 *
 * These types are the canonical contract shared between the mock API layer
 * (`lib/api.ts`) and the UI. They normalize the three data families the app
 * consumes:
 *
 *   - trades        — realized broker deals (and manual/user trades)
 *   - training_runs — the bot's training/learning sessions
 *   - evaluations   — accuracy & performance scoring for a training run
 *
 * Values are backend-agnostic: the same schemas describe Supabase rows, the
 * bot's HTTP state API responses, and the mock data used for development.
 */

// ---------------------------------------------------------------------------
// Common
// ---------------------------------------------------------------------------

/** Asset universe shared across views. Drives the asset picker + filtering. */
export type AssetId = 'gold' | 'eur' | 'btc' | 'all';

export const ASSETS: ReadonlyArray<{ id: AssetId; label: string }> = [
  { id: 'all', label: 'الكل' },
  { id: 'gold', label: 'الذهب' },
  { id: 'eur', label: 'اليورو' },
  { id: 'btc', label: 'البيتكوين' },
];

/** A browser-only practice position. It is never sent to the broker. */
export interface SimulatedPosition {
  id: string;
  asset: Exclude<AssetId, 'all'>;
  side: TradeSide;
  quantity: number;
  entryPrice: number;
}

/** Where a trade originated. */
export type TradeSource = 'bot' | 'manual';

/** Order side as rendered in the UI. */
export type TradeSide = 'buy' | 'sell';

/** A time window for KPI filtering. */
export type TimeWindow = '1D' | '1W' | '1M' | 'ALL';

// ---------------------------------------------------------------------------
// Trades
// ---------------------------------------------------------------------------

export interface Trade {
  id: string;
  /** Stable asset key, e.g. "gold", "eur", "btc". */
  asset: Exclude<AssetId, 'all'>;
  side: TradeSide | null;
  /** Lot size / contract quantity. */
  lots: number;
  source: TradeSource;
  /** Entry price. */
  entryPrice: number;
  /** Exit price (null while the trade is still open). */
  exitPrice: number | null;
  /** Realized PnL in quote currency. Negative for a loss. */
  realizedPnl: number;
  /** Open/close timestamp (ISO 8601). */
  openedAt: string;
  closedAt: string | null;
  /** Broker income-event category, when this row is an event rather than a completed trade. */
  reason?: string;
  /** Whether the underlying metric is broker-verified. */
  verified: boolean;
}

/** Aggregates over displayed rows; broker income-event count is not trade count. */
export interface TradeKpis {
  /** Demo closed-trade PnL or recognized broker PnL/fee/funding events. */
  netPnl: number;
  /** Demo-only percentage; live income rows cannot establish a trade win rate. */
  winRate: number | null;
  /** Number of displayed records, not a count of completed broker trades. */
  tradeCount: number;
}

// ---------------------------------------------------------------------------
// Training
// ---------------------------------------------------------------------------

/** Objective the training session optimizes for. */
export type TrainingObjective = 'high_accuracy' | 'balanced' | 'higher_profit';

export const OBJECTIVES: ReadonlyArray<{
  id: TrainingObjective;
  label: string;
}> = [
  { id: 'high_accuracy', label: 'High Accuracy' },
  { id: 'balanced', label: 'Balanced' },
  { id: 'higher_profit', label: 'Higher Profit' },
];

/** Maturity / cooldown verdict shown on the training status card. */
export type TrainingVerdict =
  | 'matured'
  | 'cooldown'
  | 'ready'
  | 'running'
  | 'stale';

export interface TrainingRun {
  id: string;
  objective: TrainingObjective;
  verdict: TrainingVerdict;
  /** Accuracy as a fraction (0–1) of the latest evaluation. */
  accuracy: number;
  /** Breakeven accuracy reference line (fraction 0–1). */
  breakeven: number;
  /** Whether this run's metrics are simulated / backtested (not broker-verified). */
  simulated: boolean;
  startedAt: string;
  finishedAt: string | null;
  /** ISO timestamp of the last manual trade that paused training. */
  pausedAt: string | null;
}

/** Accuracy bars used on the training card (per team member / model). */
export interface AccuracyBar {
  id: string;
  label: string;
  /** Accuracy as a fraction (0–1). */
  accuracy: number;
  breakeven: number;
  simulated: boolean;
}

/** Training-related counters shown on the training card. */
export interface TrainingCounters {
  learnedHours: number;
  pendingOutcomeHours: number;
  includedUserTrades: number;
}

// ---------------------------------------------------------------------------
// Evaluations / performance
// ---------------------------------------------------------------------------

export interface Evaluation {
  id: string;
  runId: string;
  objective: TrainingObjective;
  accuracy: number;
  breakeven: number;
  /** Return in quote currency over the evaluation window. */
  returnPct: number;
  simulated: boolean;
  evaluatedAt: string;
}

/** Performance summary for the Performance sub-tab. */
export interface PerformanceSummary {
  totalReturnPct: number | null;
  winRate: number | null;
  tradeCount: number | null;
  maxDrawdownPct: number | null;
  /** True when any metric is backtest/simulated rather than broker-verified. */
  simulated: boolean;
  source: 'live' | 'demo' | 'unavailable';
}

// ---------------------------------------------------------------------------
// API response envelopes
// ---------------------------------------------------------------------------

export interface TradesResponse {
  trades: Trade[];
  kpis: TradeKpis;
  source: 'live' | 'demo' | 'unavailable';
}

export interface TrainingResponse {
  run: TrainingRun | null;
  bars: AccuracyBar[];
  counters: TrainingCounters;
}

export interface PerformanceResponse {
  summary: PerformanceSummary;
}

// ---------------------------------------------------------------------------
// Navigation
// ---------------------------------------------------------------------------

export type TabId = 'home' | 'trades' | 'chart' | 'bot' | 'panels';

export type TradesSubTab = 'results' | 'history';
export type PanelsSubTab =
  | 'performance'
  | 'training'
  | 'manager'
  | 'members'
  | 'patterns';
