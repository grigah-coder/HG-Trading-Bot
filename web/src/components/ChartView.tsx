'use client';

import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity, ArrowDownRight, ArrowLeft, ArrowUpRight, BarChart3, Bot,
  ChevronLeft, CircleHelp, Expand, FlaskConical, Layers2, Maximize2,
  Minus, Plus, ScanLine, ShieldCheck, Sparkles, TrendingDown, TrendingUp,
  X,
} from 'lucide-react';
import { useAppState } from '@/lib/store';
import {
  exampleCandles, formatMarketPrice, marketFor, summarizeCandles,
  type ChartInterval, type Market,
} from '@/lib/market';
import type { SimulatedPosition, TradeSide } from '@/lib/types';
import AssetPicker, { MarketIcon } from './AssetPicker';
import CandlestickChart from './CandlestickChart';
import BotPositions from './BotPositions';
import Dialog from './Dialog';

const INTERVALS: Array<{ id: ChartInterval; label: string }> = [
  { id: '1m', label: '1 د' }, { id: '5m', label: '5 د' }, { id: '15m', label: '15 د' },
  { id: '1h', label: 'ساعة' }, { id: '4h', label: '4 س' }, { id: '1d', label: 'يوم' },
];

function dollars(value: number, digits = 2) {
  return `$${Math.abs(value).toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}
function signedDollars(value: number) { return `${value >= 0 ? '+' : '−'}${dollars(value)}`; }
function quantityText(value: number) { return value.toLocaleString('en-US', { maximumFractionDigits: 5 }); }

export default function ChartView() {
  const { activeAsset, setActiveAsset, setActiveTab, setPanelsSubTab, botState, practicePositions, addPracticePosition, closePracticePosition } = useAppState();
  const market = marketFor(activeAsset);
  const [interval, setInterval] = useState<ChartInterval>('15m');
  const [indicators, setIndicators] = useState(true);
  const [annotations, setAnnotations] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [side, setSide] = useState<TradeSide>('buy');
  const [quantity, setQuantity] = useState('0.001');
  const [modal, setModal] = useState<'analysis' | 'order' | 'close' | null>(null);
  const [closing, setClosing] = useState<SimulatedPosition | null>(null);
  const [feedback, setFeedback] = useState('');
  const botAge = botState?.updatedAt ? Date.now() - Date.parse(botState.updatedAt) : Infinity;
  const botFresh = Boolean(botState && !botState.dataStale && Number.isFinite(botAge) && botAge >= 0 && botAge <= 120_000);
  const botCandles = botFresh ? botState?.marketData?.symbols[market.symbol] : undefined;
  const usingBotData = Boolean(botCandles && botState?.marketData?.timeframe === interval);
  const candles = useMemo(() => usingBotData && botCandles ? botCandles : exampleCandles(market, interval), [usingBotData, botCandles, market, interval]);
  const summary = useMemo(() => summarizeCandles(candles), [candles]);
  const last = candles[candles.length - 1];
  const firstClose = candles[0].close;
  const chartMarket = usingBotData ? { ...market, price: last.close, change: ((last.close - firstClose) / firstClose) * 100 } : market;
  const chartChangePositive = chartMarket.change >= 0;
  const qty = Number(quantity);
  const notional = Number.isFinite(qty) && qty > 0 ? qty * market.price : 0;
  const canPractice = qty > 0 && Number.isFinite(qty) && notional <= 10000 && practicePositions.length < 5;
  const closeModal = useCallback(() => setModal(null), []);

  useEffect(() => { setQuantity(String(market.step)); }, [market]);
  useEffect(() => {
    if (!expanded) return;
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') setExpanded(false); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [expanded]);

  function adjustQuantity(direction: number) {
    const precision = market.step < 1 ? Math.max(0, (String(market.step).split('.')[1] ?? '').length) : 0;
    const next = Math.max(market.step, (Number(quantity) || market.step) + direction * market.step);
    setQuantity(next.toFixed(precision));
  }
  function addPosition() {
    if (!canPractice) return;
    addPracticePosition({ id: `practice-${Date.now()}`, asset: market.id, side, quantity: qty, entryPrice: market.price });
    setFeedback('تمت إضافة الصفقة للمحاكاة في هذه الجلسة فقط.');
    setModal(null);
  }
  function confirmClose() {
    if (!closing) return;
    closePracticePosition(closing.id);
    setFeedback('تم إغلاق الصفقة التجريبية محلياً، دون إرسال أمر للوسيط.');
    setClosing(null);
    setModal(null);
  }

  return (
    <div className="page chart-page">
      <div className="page-heading">
        <div><div className="eyebrow"><span /> مساحة التداول</div><h1>الشارت <span className="heading-wave">.</span></h1><p>تابع حركة السوق، واستكشف فرصك بوضوح.</p></div>
        <div className="heading-actions"><span className="demo-outline"><FlaskConical size={15} /> {usingBotData ? 'شموع البوت' : 'أسعار توضيحية'}</span><button type="button" className="button-ghost heading-analysis" onClick={() => setModal('analysis')}><Sparkles size={16} /> تحليل الشارت</button></div>
      </div>

      <div className="strip-heading"><div><span className="section-kicker">نظرة على الأسواق</span><span className="strip-subtitle">اختر أصلاً للبدء</span></div><span><i /> بيانات تجريبية وليست أسعاراً مباشرة</span></div>
      <AssetPicker />

      <div className="workspace-grid">
        <div className="workspace-main">
          <section className={`panel chart-panel ${expanded ? 'chart-expanded' : ''}`} aria-label="الرسم البياني">
            <div className="chart-summary">
              <div className="chart-identity"><MarketIcon id={market.id} /><div><div className="chart-title-line"><h2>{market.name}</h2><span className="symbol-chip">{market.symbol}</span></div><p>مقابل الدولار الأمريكي <span className="dot-separator">•</span> {usingBotData ? 'آخر إغلاق من البوت' : 'بيانات توضيحية'}</p></div></div>
              <div className="chart-quote"><div><strong dir="ltr">{formatMarketPrice(chartMarket.price, market.decimals)}</strong><span className="quote-currency"> USD</span></div><span className={`quote-change ${chartChangePositive ? '' : 'negative'}`} dir="ltr">{chartChangePositive ? <ArrowUpRight size={14} /> : <ArrowDownRight size={14} />} {chartChangePositive ? '+' : ''}{chartMarket.change.toFixed(2)}% {usingBotData && <small>· الفترة المعروضة</small>}</span></div>
            </div>
            <div className="chart-toolbar">
              <div className="intervals" role="tablist" aria-label="الإطار الزمني">
                {INTERVALS.map((item) => <button key={item.id} type="button" role="tab" aria-selected={interval === item.id} className={interval === item.id ? 'active' : ''} onClick={() => setInterval(item.id)}>{item.label}</button>)}
              </div>
              <div className="chart-tools">
                <span className="tool-divider" />
                <button type="button" className={`tool-button ${indicators ? 'selected' : ''}`} onClick={() => setIndicators(!indicators)} aria-pressed={indicators} aria-label="إظهار أو إخفاء المتوسطات" title="إظهار أو إخفاء المتوسطات"><Layers2 size={16} /><span>المؤشرات</span></button>
                <button type="button" className={`tool-button ${annotations ? 'selected' : ''}`} onClick={() => setAnnotations(!annotations)} aria-pressed={annotations} aria-label="مستويات الدعم والمقاومة" title="مستويات الدعم والمقاومة"><ScanLine size={16} /><span>المستويات</span></button>
                <button type="button" className="tool-button square" onClick={() => setExpanded(!expanded)} aria-label={expanded ? 'تصغير الشارت' : 'تكبير الشارت'} title={expanded ? 'تصغير الشارت' : 'تكبير الشارت'}>{expanded ? <X size={17} /> : <Maximize2 size={16} />}</button>
              </div>
            </div>
            <div className="chart-info-line" dir="ltr"><span>{market.symbol}</span><span>O <b>{formatMarketPrice(last.open, market.decimals)}</b></span><span>H <b>{formatMarketPrice(last.high, market.decimals)}</b></span><span>L <b>{formatMarketPrice(last.low, market.decimals)}</b></span><span>C <b className="blue-text">{formatMarketPrice(last.close, market.decimals)}</b></span><span className="chart-demo-tag">{usingBotData ? 'BOT' : 'DEMO'}</span></div>
            <CandlestickChart candles={candles} market={chartMarket} interval={interval} indicators={indicators} annotations={annotations} source={usingBotData ? 'bot' : 'demo'} />
            <div className="chart-footer"><div className="chart-legend" dir="ltr"><span><i className="legend-dot orange" /> MA 9</span><span><i className="legend-dot purple" /> MA 21</span><span><i className="legend-dot mint" /> MA 50</span><span><i className="legend-dot blue" /> Volume</span></div><span>{usingBotData ? 'آخر شموع مغلقة من البوت' : 'عرض توضيحي'} <span className="dot-separator">•</span> UTC</span></div>
            {botCandles && !usingBotData && botState?.marketData && <div className="chart-source-note">بيانات البوت متاحة للإطار {INTERVALS.find((item) => item.id === botState.marketData?.timeframe)?.label}. <button type="button" onClick={() => setInterval(botState.marketData!.timeframe)}>عرض بيانات البوت</button></div>}
          </section>

          <BotPositions />
          <section className="panel positions-panel">
            <div className="panel-header positions-header"><div><div className="panel-title-row"><h2>صفقات المحاكاة</h2><span className="count-chip">{practicePositions.length}</span></div><p>مراكز محاكاة محفوظة في هذه الجلسة فقط</p></div><button type="button" className="text-link" onClick={() => setActiveTab('trades')}>سجل الصفقات <ChevronLeft size={15} /></button></div>
            {practicePositions.length ? <div className="position-list">
              <div className="position-table-head"><span>الأصل</span><span>الكمية</span><span>سعر الدخول</span><span>الربح / الخسارة التقريبية</span><span /></div>
              {practicePositions.map((position) => {
                const item = marketFor(position.asset);
                const pnl = (item.price - position.entryPrice) * position.quantity * (position.side === 'buy' ? 1 : -1);
                return <div className="position-row" key={position.id}>
                  <button className="position-asset" type="button" onClick={() => { setActiveAsset(position.asset); window.scrollTo({ top: 0, behavior: 'smooth' }); }}><MarketIcon id={position.asset} small /><span><strong>{item.name}</strong><small><span className={position.side === 'buy' ? 'buy-text' : 'sell-text'}>{position.side === 'buy' ? 'شراء' : 'بيع'}</span> <span>· تجريبي</span></small></span></button>
                  <span className="position-number" dir="ltr">{quantityText(position.quantity)} <small>{item.unit}</small></span>
                  <span className="position-number entry-price" dir="ltr">{formatMarketPrice(position.entryPrice, item.decimals)}</span>
                  <span className={`position-pnl ${pnl >= 0 ? 'profit' : 'loss'}`} dir="ltr">{signedDollars(pnl)}</span>
                  <button type="button" className="close-position" onClick={() => { setClosing(position); setModal('close'); }}>إغلاق</button>
                </div>;
              })}
            </div> : <div className="empty-state compact-empty">لا توجد صفقات محاكاة مفتوحة. جرّب إضافة صفقة من المحاكي.</div>}
            <div className="positions-note"><CircleHelp size={14} /> الأرباح تقريبية ولا تشمل الرسوم أو الانزلاق السعري. هذه ليست مراكز الوسيط.</div>
          </section>
          {feedback && <div className="inline-feedback" role="status"><ShieldCheck size={16} /> {feedback}<button type="button" onClick={() => setFeedback('')} aria-label="إخفاء الرسالة"><X size={15} /></button></div>}
        </div>

        <aside className="workspace-aside">
          <section className="panel insights-panel">
            <div className="panel-header"><div className="panel-heading-icon"><span className="soft-icon"><Sparkles size={18} /></span><div><h2>نظرة تحليلية</h2><p>قراءة سريعة للشارت</p></div></div><span className="example-badge">{usingBotData ? 'من البوت' : 'تجريبي'}</span></div>
            <div className="insight-main"><div className="insight-icon">{summary.rising ? <TrendingUp size={20} /> : <TrendingDown size={20} />}</div><div><span className="overline">ملخص المؤشرات</span><h3>الأدلة تميل إلى {summary.rising ? 'الصعود' : 'الهبوط'}</h3><p>{usingBotData ? 'قراءة آلية لشموع البوت المغلقة، وليست توصية تداول.' : 'قراءة مبنية على الشموع التوضيحية، وليست توصية تداول.'}</p></div></div>
            <div className="sentiment-label"><span>المؤشرات الصاعدة</span><strong dir="ltr">{summary.bullish} / {summary.total}</strong></div>
            <div className="sentiment-bar" dir="ltr"><span style={{ width: `${(summary.total - summary.bullish) / summary.total * 100}%` }} /><b style={{ width: `${summary.bullish / summary.total * 100}%` }} /></div>
            <div className="sentiment-caption"><span><i className="red-dot" /> هبوط</span><span><i className="blue-dot" /> صعود</span></div>
            <div className="insight-metrics">
              <div><span>مؤشر القوة RSI</span><strong dir="ltr">{summary.rsi.toFixed(1)} <small>{summary.rsi > 70 ? 'مرتفع' : summary.rsi < 30 ? 'منخفض' : 'محايد'}</small></strong></div>
              <div><span>المتوسطات</span><strong className={summary.fast > summary.slow ? 'buy-text' : 'sell-text'}>{summary.fast > summary.slow ? 'اتجاه صاعد' : 'اتجاه هابط'}</strong></div>
              <div><span>دعم تقريبي</span><strong dir="ltr">{formatMarketPrice(summary.support, market.decimals)}</strong></div>
              <div><span>مقاومة تقريبية</span><strong dir="ltr">{formatMarketPrice(summary.resistance, market.decimals)}</strong></div>
            </div>
            <button type="button" className="insight-link" onClick={() => setModal('analysis')}>عرض التحليل بالتفصيل <ArrowLeft size={16} /></button>
          </section>

          <section className="panel order-panel">
            <div className="panel-header"><div className="panel-heading-icon"><span className="soft-icon teal"><BarChart3 size={18} /></span><div><h2>محاكي الصفقات</h2><p>تدرّب بدون مخاطرة حقيقية</p></div></div><FlaskConical className="muted-icon" size={18} /></div>
            <div className="side-switch" role="group" aria-label="اتجاه الصفقة التجريبية"><button type="button" className={side === 'buy' ? 'active buy' : ''} aria-pressed={side === 'buy'} onClick={() => setSide('buy')}><ArrowUpRight size={16} /> شراء</button><button type="button" className={side === 'sell' ? 'active sell' : ''} aria-pressed={side === 'sell'} onClick={() => setSide('sell')}><ArrowDownRight size={16} /> بيع</button></div>
            <div className="field-label"><span>الكمية</span><span>{market.unit}</span></div>
            <div className="quantity-control" dir="ltr"><button type="button" aria-label="تقليل الكمية" onClick={() => adjustQuantity(-1)}><Minus size={17} /></button><input aria-label="كمية الصفقة التجريبية" type="number" min={market.step} step={market.step} value={quantity} onChange={(event) => setQuantity(event.target.value)} /><button type="button" aria-label="زيادة الكمية" onClick={() => adjustQuantity(1)}><Plus size={17} /></button></div>
            <div className="order-calculation"><span>القيمة التقريبية</span><strong dir="ltr">{dollars(notional)}</strong></div>
            <div className="order-calculation"><span>خسارة افتراضية عند 1%</span><strong className="loss" dir="ltr">{dollars(notional * 0.01)}</strong></div>
            {!canPractice && <div className="form-hint">{practicePositions.length >= 5 ? 'الحد الأقصى 5 صفقات في المحاكاة.' : 'أدخل كمية موجبة بقيمة لا تتجاوز $10,000.'}</div>}
            <button type="button" className="button-primary order-button" onClick={() => setModal('order')} disabled={!canPractice}><span>مراجعة صفقة تجريبية</span><ArrowLeft size={17} /></button>
            <div className="order-disclaimer"><ShieldCheck size={14} /> سعر توضيحي فقط، ولن يُرسل أمر للوسيط</div>
          </section>
          <button type="button" className="committee-banner" onClick={() => { setPanelsSubTab('manager'); setActiveTab('panels'); window.scrollTo({ top: 0, behavior: 'smooth' }); }}><span className="committee-icon"><Bot size={19} /></span><span><strong>تعرّف على لجنة التحليل</strong><small>كيف يفكّر فريق الروبوت؟</small></span><ChevronLeft size={17} /></button>
        </aside>
      </div>

      {modal === 'analysis' && <Dialog title={usingBotData ? 'قراءة الشارت' : 'قراءة الشارت التجريبية'} onClose={closeModal} wide>
        <div className="dialog-intro"><span className="soft-icon"><Sparkles size={20} /></span><div><h3>الأدلة تميل إلى {summary.rising ? 'الصعود' : 'الهبوط'}</h3><p>{usingBotData ? 'تحليل بسيط لآخر الشموع المنشورة من البوت.' : 'تحليل بسيط للبيانات التوضيحية المعروضة فقط.'}</p></div><span className="example-badge">{usingBotData ? 'شموع البوت' : 'مثال تعليمي'}</span></div>
        <p className="dialog-copy">تستند هذه القراءة إلى ثلاثة مؤشرات: اتجاه المتوسطات، وموقع السعر بالنسبة للمتوسط القصير، ومؤشر القوة النسبية. ليست احتمالية ربح أو توصية بالشراء أو البيع.</p>
        <div className="analysis-list"><div><Activity size={18} /><span>اتجاه المتوسطات</span><strong>{summary.fast > summary.slow ? 'صاعد' : 'هابط'}</strong></div><div><BarChart3 size={18} /><span>مؤشر القوة النسبية RSI</span><strong dir="ltr">{summary.rsi.toFixed(1)}</strong></div><div><ScanLine size={18} /><span>دعم / مقاومة تقريبية</span><strong dir="ltr">{formatMarketPrice(summary.support, market.decimals)} / {formatMarketPrice(summary.resistance, market.decimals)}</strong></div></div>
        <div className="dialog-warning"><CircleHelp size={17} /> {usingBotData ? 'هذه قراءة للمؤشرات وليست قرار لجنة البوت أو توصية استثمارية. الشموع قد تتأخر عن السوق.' : 'الأسعار والنتائج افتراضية، ولا تعكس بيانات السوق أو قرارات لجنة البوت الفعلية.'}</div>
        <div className="dialog-actions"><button type="button" className="button-secondary" onClick={closeModal}>إغلاق</button><button type="button" className="button-primary" onClick={() => { setAnnotations(true); closeModal(); }}>إظهار المستويات على الشارت</button></div>
      </Dialog>}
      {modal === 'order' && <Dialog title="مراجعة الصفقة التجريبية" onClose={closeModal}>
        <div className="dialog-asset"><MarketIcon id={market.id} /><div><strong>{market.name}</strong><small>{market.symbol} · محاكاة محلية</small></div><span className={`trade-side ${side}`}>{side === 'buy' ? 'شراء' : 'بيع'}</span></div>
        <div className="review-rows"><div><span>الكمية</span><strong dir="ltr">{quantityText(qty)} {market.unit}</strong></div><div><span>السعر التوضيحي</span><strong dir="ltr">{formatMarketPrice(market.price, market.decimals)} USD</strong></div><div><span>القيمة التقريبية</span><strong dir="ltr">{dollars(notional)}</strong></div><div><span>خسارة افتراضية عند 1%</span><strong dir="ltr" className="loss">{dollars(notional * 0.01)}</strong></div></div>
        <div className="dialog-warning"><ShieldCheck size={17} /> محاكاة في المتصفح فقط. لا أمر حقيقي، ولا وقف خسارة فعلي. لا تشمل النتائج الرسوم والانزلاق.</div>
        <div className="dialog-actions"><button type="button" className="button-secondary" onClick={closeModal}>إلغاء</button><button type="button" className="button-primary" disabled={!canPractice} onClick={addPosition}>إضافة للمحاكاة</button></div>
      </Dialog>}
      {modal === 'close' && closing && <Dialog title="إغلاق الصفقة التجريبية؟" onClose={closeModal}>
        <p className="dialog-copy">سيتم حذف مركز {marketFor(closing.asset).name} من محاكاة هذه الجلسة فقط. لن يُرسل أي أمر إلى الوسيط.</p>
        <div className="dialog-actions"><button type="button" className="button-secondary" onClick={closeModal}>تراجع</button><button type="button" className="button-primary" onClick={confirmClose}>إغلاق المحاكاة</button></div>
      </Dialog>}
    </div>
  );
}
