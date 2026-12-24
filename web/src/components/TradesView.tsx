'use client';

import { useEffect, useState } from 'react';
import { useAppState } from '@/lib/store';
import { fetchTrades } from '@/lib/api';
import type {
  Trade,
  TimeWindow,
  TradesResponse,
  TradesSubTab,
} from '@/lib/types';
import {
  formatDate,
  formatLots,
  formatNumber,
  formatPctValue,
  formatPnl,
} from '@/lib/format';

const WINDOWS: ReadonlyArray<TimeWindow> = ['1D', '1W', '1M', 'ALL'];

const SUB_TABS: ReadonlyArray<{ id: TradesSubTab; label: string }> = [
  { id: 'results', label: 'النتائج' },
  { id: 'history', label: 'السجل' },
];

const ASSET_SYMBOL: Record<string, string> = {
  gold: 'XAU',
  eur: 'EUR',
  btc: 'BTC',
};

export default function TradesView() {
  const { activeAsset, tradesSubTab, setTradesSubTab } = useAppState();
  const [window, setWindow] = useState<TimeWindow>('1W');
  const [data, setData] = useState<TradesResponse | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    fetchTrades(activeAsset, window)
      .then((res) => {
        if (!cancelled) setData(res);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeAsset, window]);

  const kpis = data?.kpis ?? { netPnl: 0, winRate: 0, tradeCount: 0 };

  return (
    <div>
      {/* KPI strip */}
      <div className="kpi-strip">
        <div className="kpi">
          <div className="kpi-label">صافي الربح</div>
          <div
            className={`kpi-value ${kpis.netPnl > 0 ? 'profit' : kpis.netPnl < 0 ? 'loss' : ''}`}
          >
            {formatPnl(kpis.netPnl)}
          </div>
        </div>
        <div className="kpi">
          <div className="kpi-label">نسبة الفوز</div>
          <div className="kpi-value">{formatPctValue(kpis.winRate)}</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">عدد الصفقات</div>
          <div className="kpi-value">{kpis.tradeCount}</div>
        </div>
      </div>

      {/* Time window */}
      <div className="sub-tabs">
        {WINDOWS.map((w) => (
          <button
            key={w}
            type="button"
            className={`sub-tab ${window === w ? 'active' : ''}`}
            onClick={() => setWindow(w)}
          >
            {w}
          </button>
        ))}
      </div>

      {/* Results / History sub-tabs */}
      <div className="sub-tabs">
        {SUB_TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            className={`sub-tab ${tradesSubTab === t.id ? 'active' : ''}`}
            onClick={() => setTradesSubTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </div>

      <div className="card">
        <div className="card-title">
          <span>
            {tradesSubTab === 'results' ? 'نتائج الصفقات' : 'سجل الصفقات'}
          </span>
          <span className="dim">{window}</span>
        </div>

        {loading ? (
          <div className="empty-state">جاري التحميل…</div>
        ) : !data || data.trades.length === 0 ? (
          <div className="empty-state">لا توجد صفقات لهذا الأصل.</div>
        ) : (
          <TradeList trades={data.trades} resultsOnly={tradesSubTab === 'results'} />
        )}
      </div>
    </div>
  );
}

function TradeList({
  trades,
  resultsOnly,
}: {
  trades: Trade[];
  resultsOnly: boolean;
}) {
  const shown = resultsOnly
    ? trades.filter((t) => t.exitPrice !== null)
    : trades;

  if (shown.length === 0) {
    return <div className="empty-state">لا توجد سجلات متاحة.</div>;
  }

  return (
    <div>
      {shown.map((trade) => (
        <TradeRow key={trade.id} trade={trade} />
      ))}
    </div>
  );
}

function TradeRow({ trade }: { trade: Trade }) {
  const isProfit = trade.realizedPnl > 0;
  const isLoss = trade.realizedPnl < 0;
  const sideLabel = trade.side === 'buy' ? 'شراء' : 'بيع';
  const isClosed = trade.exitPrice !== null;

  return (
    <div className="trade-row">
      <div className="trade-asset">
        <div className="trade-asset-label">
          {trade.asset === 'gold' ? 'ذهب' : trade.asset === 'eur' ? 'يورو' : 'بيتكوين'}
        </div>
        <div className="trade-asset-sym">{ASSET_SYMBOL[trade.asset]}</div>
      </div>

      <div className={`trade-side ${trade.side}`}>{sideLabel}</div>

      <div className="trade-details">
        <div className="trade-price-line">
          <span>
            {formatNumber(trade.entryPrice)} →{' '}
            {trade.exitPrice !== null ? formatNumber(trade.exitPrice) : '—'}
          </span>
          <span>{formatLots(trade.lots)} لوت</span>
        </div>
        <div className="trade-meta">
          <span className={`trade-source-badge ${trade.source}`}>
            {trade.source === 'bot' ? 'بوت' : 'يدوي'}
          </span>
          <span>{isClosed ? formatDate(trade.closedAt ?? trade.openedAt) : formatDate(trade.openedAt)}</span>
        </div>
      </div>

      <div className="trade-pnl">
        <div
          className={`trade-pnl-val ${isProfit ? 'profit' : isLoss ? 'loss' : ''}`}
        >
          {isClosed ? formatPnl(trade.realizedPnl) : 'مفتوح'}
        </div>
        {!trade.verified && <span className="verified-tag">غير موثّق</span>}
      </div>
    </div>
  );
}
