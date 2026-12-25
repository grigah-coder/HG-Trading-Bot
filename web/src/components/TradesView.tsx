'use client';

import { useEffect, useState } from 'react';
import { ArrowDownRight, ArrowUpRight, ChartNoAxesCombined, CircleHelp, History, Wallet } from 'lucide-react';
import { useAppState } from '@/lib/store';
import { fetchTrades } from '@/lib/api';
import { ASSETS, type TimeWindow, type TradesResponse } from '@/lib/types';
import { formatDate, formatLots, formatNumber, formatPctValue, formatPnl } from '@/lib/format';
import { marketFor } from '@/lib/market';
import { MarketIcon } from './AssetPicker';

const WINDOWS: Array<{ id: TimeWindow; label: string }> = [{ id: '1D', label: 'اليوم' }, { id: '1W', label: 'أسبوع' }, { id: '1M', label: 'شهر' }, { id: 'ALL', label: 'الكل' }];

export default function TradesView() {
  const { activeAsset, setActiveAsset, tradesSubTab, setTradesSubTab } = useAppState();
  const [window, setWindow] = useState<TimeWindow>('1W');
  const [data, setData] = useState<TradesResponse | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    fetchTrades(activeAsset, window).then((result) => { if (!cancelled) setData(result); }).finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [activeAsset, window]);
  const kpis = data?.kpis ?? { netPnl: 0, winRate: null, tradeCount: 0 };
  const showValues = !loading && data && data.source !== 'unavailable';
  const rows = tradesSubTab === 'results' ? data?.trades.filter((trade) => trade.closedAt !== null && trade.exitPrice !== null && trade.side !== null) : data?.trades;
  return (
    <div className="page simple-page">
      <div className="page-heading"><div><div className="eyebrow"><span /> سجل التداول</div><h1>الصفقات<span className="heading-wave">.</span></h1><p>تابع نتائجك وسجل عملياتك في مكان واحد.</p></div><span className="demo-outline">{data?.source === 'demo' ? 'بيانات توضيحية' : data?.source === 'live' ? 'بيانات منشورة من البوت' : 'مصدر البيانات غير متاح'}</span></div>
      <div className="filter-line"><div className="filter-group" role="group" aria-label="فلتر الأصل">{ASSETS.map((asset) => <button key={asset.id} type="button" className={activeAsset === asset.id ? 'active' : ''} onClick={() => setActiveAsset(asset.id)}>{asset.label}</button>)}</div><div className="filter-group" role="group" aria-label="الفترة الزمنية">{WINDOWS.map((item) => <button key={item.id} type="button" className={window === item.id ? 'active' : ''} onClick={() => setWindow(item.id)}>{item.label}</button>)}</div></div>
      <div className="stats-grid">
        <div className="panel stat-card"><span className="stat-icon teal"><Wallet size={19} /></span><div><span>صافي النتائج المحققة</span><strong className={kpis.netPnl >= 0 ? 'profit' : 'loss'} dir="ltr">{showValues ? `${formatPnl(kpis.netPnl)} $` : '—'}</strong><small>{data?.source === 'demo' ? 'مثال توضيحي' : 'من العمليات المنشورة'}</small></div></div>
        <div className="panel stat-card"><span className="stat-icon blue"><ChartNoAxesCombined size={19} /></span><div><span>نسبة النتائج الموجبة</span><strong dir="ltr">{showValues && kpis.winRate != null ? formatPctValue(kpis.winRate) : '—'}</strong><small>{data?.source === 'live' ? 'غير متاحة من سجلات الدخل' : 'من أمثلة المحاكاة'}</small></div></div>
        <div className="panel stat-card"><span className="stat-icon gold"><History size={19} /></span><div><span>سجلات الوسيط</span><strong>{showValues ? kpis.tradeCount : '—'}</strong><small>عدد السجلات المعروضة (حد أقصى 100)</small></div></div>
      </div>
      <section className="panel history-panel">
        <div className="panel-header"><div><h2>سجل العمليات</h2><p>{data?.source === 'demo' ? 'أمثلة تجريبية للعرض فقط' : 'عمليات البوت المنشورة من الوسيط التجريبي'}</p></div><div className="segmented"><button type="button" className={tradesSubTab === 'results' ? 'active' : ''} onClick={() => setTradesSubTab('results')}>النتائج</button><button type="button" className={tradesSubTab === 'history' ? 'active' : ''} onClick={() => setTradesSubTab('history')}>السجل</button></div></div>
        {loading ? <div className="empty-state">جارٍ تحميل العمليات…</div> : data?.source === 'unavailable' ? <div className="empty-state">تعذّر تحميل البيانات. تحقق من اتصال مصدر البيانات ثم حاول مجدداً.</div> : !rows?.length ? <div className="empty-state">لا توجد عمليات في هذه الفترة.</div> : <div className="history-list">{rows.map((trade) => {
          const market = marketFor(trade.asset);
          return <div className="history-row" key={trade.id}><div className="position-asset"><MarketIcon id={trade.asset} small /><span><strong>{market.name}</strong><small>{market.symbol}</small></span></div><span className={`trade-side ${trade.side ?? 'neutral'}`}>{trade.side === 'buy' ? <ArrowUpRight size={13} /> : trade.side === 'sell' ? <ArrowDownRight size={13} /> : null}{trade.side === 'buy' ? 'شراء' : trade.side === 'sell' ? 'بيع' : 'تسوية'}</span><span className="history-meta" dir="ltr">{trade.lots > 0 ? `${formatLots(trade.lots)} ${market.unit}` : '—'}</span><span className="history-meta" dir="ltr">{trade.entryPrice > 0 ? formatNumber(trade.entryPrice, market.decimals) : '—'}{trade.exitPrice !== null ? ` → ${formatNumber(trade.exitPrice, market.decimals)}` : ''}</span><span className="history-date">{formatDate(trade.closedAt ?? trade.openedAt)}</span><strong className={trade.realizedPnl >= 0 ? 'profit' : 'loss'} dir="ltr">{trade.verified || trade.closedAt ? `${formatPnl(trade.realizedPnl)} 'use client';

import { useEffect, useState } from 'react';
import { ArrowDownRight, ArrowUpRight, ChartNoAxesCombined, CircleHelp, History, Wallet } from 'lucide-react';
import { useAppState } from '@/lib/store';
import { fetchTrades } from '@/lib/api';
import { ASSETS, type TimeWindow, type TradesResponse } from '@/lib/types';
import { formatDate, formatLots, formatNumber, formatPctValue, formatPnl } from '@/lib/format';
import { marketFor } from '@/lib/market';
import { MarketIcon } from './AssetPicker';

const WINDOWS: Array<{ id: TimeWindow; label: string }> = [{ id: '1D', label: 'اليوم' }, { id: '1W', label: 'أسبوع' }, { id: '1M', label: 'شهر' }, { id: 'ALL', label: 'الكل' }];

export default function TradesView() {
  const { activeAsset, setActiveAsset, tradesSubTab, setTradesSubTab } = useAppState();
  const [window, setWindow] = useState<TimeWindow>('1W');
  const [data, setData] = useState<TradesResponse | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    fetchTrades(activeAsset, window).then((result) => { if (!cancelled) setData(result); }).finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [activeAsset, window]);
  const kpis = data?.kpis ?? { netPnl: 0, winRate: null, tradeCount: 0 };
  const showValues = !loading && data && data.source !== 'unavailable';
  const rows = tradesSubTab === 'results' ? data?.trades.filter((trade) => trade.closedAt !== null && trade.exitPrice !== null && trade.side !== null) : data?.trades;
  return (
    <div className="page simple-page">
      <div className="page-heading"><div><div className="eyebrow"><span /> سجل التداول</div><h1>الصفقات<span className="heading-wave">.</span></h1><p>تابع نتائجك وسجل عملياتك في مكان واحد.</p></div><span className="demo-outline">{data?.source === 'demo' ? 'بيانات توضيحية' : data?.source === 'live' ? 'بيانات منشورة من البوت' : 'مصدر البيانات غير متاح'}</span></div>
      <div className="filter-line"><div className="filter-group" role="group" aria-label="فلتر الأصل">{ASSETS.map((asset) => <button key={asset.id} type="button" className={activeAsset === asset.id ? 'active' : ''} onClick={() => setActiveAsset(asset.id)}>{asset.label}</button>)}</div><div className="filter-group" role="group" aria-label="الفترة الزمنية">{WINDOWS.map((item) => <button key={item.id} type="button" className={window === item.id ? 'active' : ''} onClick={() => setWindow(item.id)}>{item.label}</button>)}</div></div>
      <div className="stats-grid">
        <div className="panel stat-card"><span className="stat-icon teal"><Wallet size={19} /></span><div><span>صافي النتائج المحققة</span><strong className={kpis.netPnl >= 0 ? 'profit' : 'loss'} dir="ltr">{showValues ? `${formatPnl(kpis.netPnl)} $` : '—'}</strong><small>{data?.source === 'demo' ? 'مثال توضيحي' : 'من العمليات المنشورة'}</small></div></div>
        <div className="panel stat-card"><span className="stat-icon blue"><ChartNoAxesCombined size={19} /></span><div><span>نسبة النتائج الموجبة</span><strong dir="ltr">{showValues && kpis.winRate != null ? formatPctValue(kpis.winRate) : '—'}</strong><small>{data?.source === 'live' ? 'غير متاحة من سجلات الدخل' : 'من أمثلة المحاكاة'}</small></div></div>
        <div className="panel stat-card"><span className="stat-icon gold"><History size={19} /></span><div><span>سجلات الوسيط</span><strong>{showValues ? kpis.tradeCount : '—'}</strong><small>عدد السجلات المعروضة (حد أقصى 100)</small></div></div>
      </div>
      <section className="panel history-panel">
        <div className="panel-header"><div><h2>سجل العمليات</h2><p>{data?.source === 'demo' ? 'أمثلة تجريبية للعرض فقط' : 'عمليات البوت المنشورة من الوسيط التجريبي'}</p></div><div className="segmented"><button type="button" className={tradesSubTab === 'results' ? 'active' : ''} onClick={() => setTradesSubTab('results')}>النتائج</button><button type="button" className={tradesSubTab === 'history' ? 'active' : ''} onClick={() => setTradesSubTab('history')}>السجل</button></div></div>
        {loading ? <div className="empty-state">جارٍ تحميل العمليات…</div> : data?.source === 'unavailable' ? <div className="empty-state">تعذّر تحميل البيانات. تحقق من اتصال مصدر البيانات ثم حاول مجدداً.</div> : !rows?.length ? <div className="empty-state">لا توجد عمليات في هذه الفترة.</div> : <div className="history-list">{rows.map((trade) => {
          const market = marketFor(trade.asset);
          return <div className="history-row" key={trade.id}><div className="position-asset"><MarketIcon id={trade.asset} small /><span><strong>{market.name}</strong><small>{market.symbol}</small></span></div><span className={`trade-side ${trade.side ?? 'neutral'}`}>{trade.side === 'buy' ? <ArrowUpRight size={13} /> : trade.side === 'sell' ? <ArrowDownRight size={13} /> : null}{trade.side === 'buy' ? 'شراء' : trade.side === 'sell' ? 'بيع' : 'تسوية'}</span><span className="history-meta" dir="ltr">{trade.lots > 0 ? `${formatLots(trade.lots)} ${market.unit}` : '—'}</span><span className="history-meta" dir="ltr">{trade.entryPrice > 0 ? formatNumber(trade.entryPrice, market.decimals) : '—'}{trade.exitPrice !== null ? ` → ${formatNumber(trade.exitPrice, market.decimals)}` : ''}</span><span className="history-date">{formatDate(trade.closedAt ?? trade.openedAt)}</span><strong className={trade.realizedPnl >= 0 ? 'profit' : 'loss'} dir="ltr">{trade.verified || trade.closedAt ? `${formatPnl(trade.realizedPnl)} 'use client';

import { useEffect, useState } from 'react';
import { ArrowDownRight, ArrowUpRight, ChartNoAxesCombined, CircleHelp, History, Wallet } from 'lucide-react';
import { useAppState } from '@/lib/store';
import { fetchTrades } from '@/lib/api';
import { ASSETS, type TimeWindow, type TradesResponse } from '@/lib/types';
import { formatDate, formatLots, formatNumber, formatPctValue, formatPnl } from '@/lib/format';
import { marketFor } from '@/lib/market';
import { MarketIcon } from './AssetPicker';

const WINDOWS: Array<{ id: TimeWindow; label: string }> = [{ id: '1D', label: 'اليوم' }, { id: '1W', label: 'أسبوع' }, { id: '1M', label: 'شهر' }, { id: 'ALL', label: 'الكل' }];

export default function TradesView() {
  const { activeAsset, setActiveAsset, tradesSubTab, setTradesSubTab } = useAppState();
  const [window, setWindow] = useState<TimeWindow>('1W');
  const [data, setData] = useState<TradesResponse | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    fetchTrades(activeAsset, window).then((result) => { if (!cancelled) setData(result); }).finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [activeAsset, window]);
  const kpis = data?.kpis ?? { netPnl: 0, winRate: null, tradeCount: 0 };
  const showValues = !loading && data && data.source !== 'unavailable';
  const rows = tradesSubTab === 'results' ? data?.trades.filter((trade) => trade.closedAt !== null && trade.exitPrice !== null && trade.side !== null) : data?.trades;
  return (
    <div className="page simple-page">
      <div className="page-heading"><div><div className="eyebrow"><span /> سجل التداول</div><h1>الصفقات<span className="heading-wave">.</span></h1><p>تابع نتائجك وسجل عملياتك في مكان واحد.</p></div><span className="demo-outline">{data?.source === 'demo' ? 'بيانات توضيحية' : data?.source === 'live' ? 'بيانات منشورة من البوت' : 'مصدر البيانات غير متاح'}</span></div>
      <div className="filter-line"><div className="filter-group" role="group" aria-label="فلتر الأصل">{ASSETS.map((asset) => <button key={asset.id} type="button" className={activeAsset === asset.id ? 'active' : ''} onClick={() => setActiveAsset(asset.id)}>{asset.label}</button>)}</div><div className="filter-group" role="group" aria-label="الفترة الزمنية">{WINDOWS.map((item) => <button key={item.id} type="button" className={window === item.id ? 'active' : ''} onClick={() => setWindow(item.id)}>{item.label}</button>)}</div></div>
      <div className="stats-grid">
        <div className="panel stat-card"><span className="stat-icon teal"><Wallet size={19} /></span><div><span>صافي النتائج المحققة</span><strong className={kpis.netPnl >= 0 ? 'profit' : 'loss'} dir="ltr">{showValues ? `${formatPnl(kpis.netPnl)} $` : '—'}</strong><small>{data?.source === 'demo' ? 'مثال توضيحي' : 'من العمليات المنشورة'}</small></div></div>
        <div className="panel stat-card"><span className="stat-icon blue"><ChartNoAxesCombined size={19} /></span><div><span>نسبة النتائج الموجبة</span><strong dir="ltr">{showValues && kpis.winRate != null ? formatPctValue(kpis.winRate) : '—'}</strong><small>{data?.source === 'live' ? 'غير متاحة من سجلات الدخل' : 'من أمثلة المحاكاة'}</small></div></div>
        <div className="panel stat-card"><span className="stat-icon gold"><History size={19} /></span><div><span>سجلات الوسيط</span><strong>{showValues ? kpis.tradeCount : '—'}</strong><small>عدد السجلات المعروضة (حد أقصى 100)</small></div></div>
      </div>
      <section className="panel history-panel">
        <div className="panel-header"><div><h2>سجل العمليات</h2><p>{data?.source === 'demo' ? 'أمثلة تجريبية للعرض فقط' : 'عمليات البوت المنشورة من الوسيط التجريبي'}</p></div><div className="segmented"><button type="button" className={tradesSubTab === 'results' ? 'active' : ''} onClick={() => setTradesSubTab('results')}>النتائج</button><button type="button" className={tradesSubTab === 'history' ? 'active' : ''} onClick={() => setTradesSubTab('history')}>السجل</button></div></div>
        {loading ? <div className="empty-state">جارٍ تحميل العمليات…</div> : data?.source === 'unavailable' ? <div className="empty-state">تعذّر تحميل البيانات. تحقق من اتصال مصدر البيانات ثم حاول مجدداً.</div> : !rows?.length ? <div className="empty-state">لا توجد عمليات في هذه الفترة.</div> : <div className="history-list">{rows.map((trade) => {
          const market = marketFor(trade.asset);
          return <div className="history-row" key={trade.id}><div className="position-asset"><MarketIcon id={trade.asset} small /><span><strong>{market.name}</strong><small>{market.symbol}</small></span></div><span className={`trade-side ${trade.side ?? 'neutral'}`}>{trade.side === 'buy' ? <ArrowUpRight size={13} /> : trade.side === 'sell' ? <ArrowDownRight size={13} /> : null}{trade.side === 'buy' ? 'شراء' : trade.side === 'sell' ? 'بيع' : 'تسوية'}</span><span className="history-meta" dir="ltr">{trade.lots > 0 ? `${formatLots(trade.lots)} ${market.unit}` : '—'}</span><span className="history-meta" dir="ltr">{trade.entryPrice > 0 ? formatNumber(trade.entryPrice, market.decimals) : '—'}{trade.exitPrice !== null ? ` → ${formatNumber(trade.exitPrice, market.decimals)}` : ''}</span><span className="history-date">{formatDate(trade.closedAt ?? trade.openedAt)}</span><strong className={trade.realizedPnl >= 0 ? 'profit' : 'loss'} dir="ltr">{trade.verified || trade.closedAt ? `${formatPnl(trade.realizedPnl)} 'use client';

import { useEffect, useState } from 'react';
import { ArrowDownRight, ArrowUpRight, ChartNoAxesCombined, CircleHelp, History, Wallet } from 'lucide-react';
import { useAppState } from '@/lib/store';
import { fetchTrades } from '@/lib/api';
import { ASSETS, type TimeWindow, type TradesResponse } from '@/lib/types';
import { formatDate, formatLots, formatNumber, formatPctValue, formatPnl } from '@/lib/format';
import { marketFor } from '@/lib/market';
import { MarketIcon } from './AssetPicker';

const WINDOWS: Array<{ id: TimeWindow; label: string }> = [{ id: '1D', label: 'اليوم' }, { id: '1W', label: 'أسبوع' }, { id: '1M', label: 'شهر' }, { id: 'ALL', label: 'الكل' }];

export default function TradesView() {
  const { activeAsset, setActiveAsset, tradesSubTab, setTradesSubTab } = useAppState();
  const [window, setWindow] = useState<TimeWindow>('1W');
  const [data, setData] = useState<TradesResponse | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    fetchTrades(activeAsset, window).then((result) => { if (!cancelled) setData(result); }).finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [activeAsset, window]);
  const kpis = data?.kpis ?? { netPnl: 0, winRate: null, tradeCount: 0 };
  const showValues = !loading && data && data.source !== 'unavailable';
  const rows = tradesSubTab === 'results' ? data?.trades.filter((trade) => trade.closedAt !== null && trade.exitPrice !== null && trade.side !== null) : data?.trades;
  return (
    <div className="page simple-page">
      <div className="page-heading"><div><div className="eyebrow"><span /> سجل التداول</div><h1>الصفقات<span className="heading-wave">.</span></h1><p>تابع نتائجك وسجل عملياتك في مكان واحد.</p></div><span className="demo-outline">{data?.source === 'demo' ? 'بيانات توضيحية' : data?.source === 'live' ? 'بيانات منشورة من البوت' : 'مصدر البيانات غير متاح'}</span></div>
      <div className="filter-line"><div className="filter-group" role="group" aria-label="فلتر الأصل">{ASSETS.map((asset) => <button key={asset.id} type="button" className={activeAsset === asset.id ? 'active' : ''} onClick={() => setActiveAsset(asset.id)}>{asset.label}</button>)}</div><div className="filter-group" role="group" aria-label="الفترة الزمنية">{WINDOWS.map((item) => <button key={item.id} type="button" className={window === item.id ? 'active' : ''} onClick={() => setWindow(item.id)}>{item.label}</button>)}</div></div>
      <div className="stats-grid">
        <div className="panel stat-card"><span className="stat-icon teal"><Wallet size={19} /></span><div><span>صافي النتائج المحققة</span><strong className={kpis.netPnl >= 0 ? 'profit' : 'loss'} dir="ltr">{showValues ? `${formatPnl(kpis.netPnl)} $` : '—'}</strong><small>{data?.source === 'demo' ? 'مثال توضيحي' : 'من العمليات المنشورة'}</small></div></div>
        <div className="panel stat-card"><span className="stat-icon blue"><ChartNoAxesCombined size={19} /></span><div><span>نسبة النتائج الموجبة</span><strong dir="ltr">{showValues && kpis.winRate != null ? formatPctValue(kpis.winRate) : '—'}</strong><small>{data?.source === 'live' ? 'غير متاحة من سجلات الدخل' : 'من أمثلة المحاكاة'}</small></div></div>
        <div className="panel stat-card"><span className="stat-icon gold"><History size={19} /></span><div><span>سجلات الوسيط</span><strong>{showValues ? kpis.tradeCount : '—'}</strong><small>عدد السجلات المعروضة (حد أقصى 100)</small></div></div>
      </div>
      <section className="panel history-panel">
        <div className="panel-header"><div><h2>سجل العمليات</h2><p>{data?.source === 'demo' ? 'أمثلة تجريبية للعرض فقط' : 'عمليات البوت المنشورة من الوسيط التجريبي'}</p></div><div className="segmented"><button type="button" className={tradesSubTab === 'results' ? 'active' : ''} onClick={() => setTradesSubTab('results')}>النتائج</button><button type="button" className={tradesSubTab === 'history' ? 'active' : ''} onClick={() => setTradesSubTab('history')}>السجل</button></div></div>
        {loading ? <div className="empty-state">جارٍ تحميل العمليات…</div> : data?.source === 'unavailable' ? <div className="empty-state">تعذّر تحميل البيانات. تحقق من اتصال مصدر البيانات ثم حاول مجدداً.</div> : !rows?.length ? <div className="empty-state">لا توجد عمليات في هذه الفترة.</div> : <div className="history-list">{rows.map((trade) => {
          const market = marketFor(trade.asset);
          return <div className="history-row" key={trade.id}><div className="position-asset"><MarketIcon id={trade.asset} small /><span><strong>{market.name}</strong><small>{market.symbol}</small></span></div><span className={`trade-side ${trade.side ?? 'neutral'}`}>{trade.side === 'buy' ? <ArrowUpRight size={13} /> : trade.side === 'sell' ? <ArrowDownRight size={13} /> : null}{trade.side === 'buy' ? 'شراء' : trade.side === 'sell' ? 'بيع' : 'تسوية'}</span><span className="history-meta" dir="ltr">{trade.lots > 0 ? `${formatLots(trade.lots)} ${market.unit}` : '—'}</span><span className="history-meta" dir="ltr">{trade.entryPrice > 0 ? formatNumber(trade.entryPrice, market.decimals) : '—'}{trade.exitPrice !== null ? ` → ${formatNumber(trade.exitPrice, market.decimals)}` : ''}</span><span className="history-date">{formatDate(trade.closedAt ?? trade.openedAt)}</span><strong className={trade.realizedPnl >= 0 ? 'profit' : 'loss'} dir="ltr">{trade.verified || trade.closedAt ? formatPnl(trade.realizedPnl) + ' 
        })}</div>}
        <div className="positions-note"><CircleHelp size={14} /> {data?.source === 'demo' ? 'هذه أرقام افتراضية وليست نتائج فعلية.' : 'آخر 100 سجل منشور للأصول المعروضة فقط؛ قد تشمل رسوماً وتمويلاً وليست صفقات مكتملة. التاريخ هو وقت الحدث إن توفر، وإلا وقت النشر. السجلات القديمة قد تتكرر.'}</div>
      </section>
    </div>
  );
}
 : '—'}</strong></div>;
        })}</div>}
        <div className="positions-note"><CircleHelp size={14} /> {data?.source === 'demo' ? 'هذه أرقام افتراضية وليست نتائج فعلية.' : 'آخر 100 سجل منشور للأصول المعروضة فقط؛ قد تشمل رسوماً وتمويلاً وليست صفقات مكتملة. التاريخ هو وقت الحدث إن توفر، وإلا وقت النشر. السجلات القديمة قد تتكرر.'}</div>
      </section>
    </div>
  );
}
