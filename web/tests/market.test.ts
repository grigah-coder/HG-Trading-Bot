import assert from 'node:assert/strict';
import test from 'node:test';
import { computeKpis, parseMarketData } from '../src/lib/api';
import { exampleCandles, marketFor, summarizeCandles } from '../src/lib/market';
import type { Trade } from '../src/lib/types';

const snapshot = Date.parse('2026-12-24T12:00:00Z');
const interval = 300_000;
function candles(count = 30) {
  return Array.from({ length: count }, (_, i) => ({
    timestamp: snapshot - (count - i) * interval,
    open: 100, high: 103, low: 99, close: 101 + i / 100, volume: 0,
  }));
}
function raw(rows: unknown[], timeframe = '5 minutes') {
  return { market_bars: { timeframe, symbols: { BTCUSDT: rows } } };
}

test('accepts recent, closed and contiguous bot candles', () => {
  const parsed = parseMarketData(raw(candles()), snapshot);
  assert.equal(parsed?.timeframe, '5m');
  assert.equal(parsed?.symbols.BTCUSDT.length, 30);
  assert.equal(parsed?.symbols.BTCUSDT.at(-1)?.timestamp, snapshot - interval);
});

test('accepts the bot default 1m candles', () => {
  const step = 60_000;
  const rows = Array.from({ length: 30 }, (_, i) => ({
    timestamp: snapshot - (30 - i) * step,
    open: 100, high: 103, low: 99, close: 101 + i / 100, volume: 0,
  }));
  const parsed = parseMarketData(raw(rows, '1m'), snapshot);
  assert.equal(parsed?.timeframe, '1m');
  assert.equal(parsed?.symbols.BTCUSDT.length, 30);
});

test('rejects stale, incomplete and too-short chart histories', () => {
  assert.equal(parseMarketData(raw(candles()), snapshot + 3 * interval), null);
  assert.equal(parseMarketData(raw(candles(20)), snapshot), null);
  const broken = candles();
  broken[25].high = 50;
  assert.equal(parseMarketData(raw(broken), snapshot), null);
  const future = candles(20);
  future.push({ ...future[19], timestamp: snapshot });
  assert.equal(parseMarketData(raw(future), snapshot), null);
  assert.equal(parseMarketData(raw(candles(), 'unsupported'), snapshot), null);
});

test('keeps a long contiguous suffix after a missing candle', () => {
  const rows = candles(50);
  rows.splice(10, 1);
  const parsed = parseMarketData(raw(rows), snapshot);
  assert.equal(parsed?.symbols.BTCUSDT.length, 39);
});

test('example candles are reproducible and match the example quote', () => {
  const market = marketFor('btc');
  const one = exampleCandles(market, '15m');
  assert.deepEqual(one, exampleCandles(market, '15m'));
  assert.equal(one.at(-1)?.close, market.price);
  assert.ok(Number.isFinite(summarizeCandles(one).rsi));
});

test('published income does not imply a trade win rate', () => {
  const record: Trade = {
    id: '1', asset: 'btc', side: null, lots: 0, source: 'bot', entryPrice: 0,
    exitPrice: null, realizedPnl: 5, openedAt: '2026-12-24T11:00:00Z',
    closedAt: null, reason: 'REALIZED_PNL', verified: true,
  };
  assert.deepEqual(computeKpis([record]), { netPnl: 5, winRate: null, tradeCount: 1 });
});


test('income events are not treated as closed trades or win-rate samples', () => {
  const realized: Trade = {
    id: 'pnl', asset: 'btc', side: null, lots: 0, source: 'bot',
    entryPrice: 0, exitPrice: null, realizedPnl: 5,
    openedAt: '2026-12-24T11:00:00Z', closedAt: null,
    reason: 'REALIZED_PNL', verified: true,
  };
  const transfer: Trade = {
    ...realized, id: 'transfer', realizedPnl: -100, reason: 'TRANSFER',
  };
  assert.deepEqual(computeKpis([realized, transfer]), {
    netPnl: 5, winRate: null, tradeCount: 2,
  });
});

test('demo KPI win rate counts only paired completed trades', () => {
  const demo: Trade = {
    id: 'demo', asset: 'btc', side: 'buy', lots: 0.01, source: 'bot',
    entryPrice: 100, exitPrice: 110, realizedPnl: 10,
    openedAt: '2026-12-24T10:00:00Z', closedAt: '2026-12-24T11:00:00Z',
    verified: false,
  };
  assert.deepEqual(computeKpis([demo]), {
    netPnl: 10, winRate: 100, tradeCount: 1,
  });
});
