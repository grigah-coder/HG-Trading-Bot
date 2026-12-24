'use client';

import { Activity, ArrowLeft, Bot, CandlestickChart, ShieldCheck, Sparkles } from 'lucide-react';
import { useAppState } from '@/lib/store';
import AssetPicker from './AssetPicker';

export default function HomeView() {
  const { setActiveTab, botState, botLoading, practicePositions } = useAppState();
  const age = botState?.updatedAt ? Date.now() - Date.parse(botState.updatedAt) : Infinity;
  const stale = Boolean(botState && (!Number.isFinite(age) || age < 0 || age > 120_000 || botState.dataStale));
  const status = botLoading ? 'جارٍ الاتصال…' : !botState ? 'غير متصل' : stale ? 'بيانات قديمة' : botState.circuitBreaker ? 'توقف وقائي' : botState.running ? 'قيد التشغيل' : 'متوقف';
  return (
    <div className="page simple-page">
      <div className="page-heading"><div><div className="eyebrow"><span /> أهلاً بك في HG Trading</div><h1>نظرة عامة<span className="heading-wave">.</span></h1><p>كل ما يهمك في مساحة واحدة، لتبدأ يومك بوضوح.</p></div><span className="demo-outline"><ShieldCheck size={15} /> وضع تجريبي</span></div>
      <div className="home-hero panel"><div><span className="hero-eyebrow"><Sparkles size={15} /> مساحة أذكى للمتابعة</span><h2>راقب السوق.<br /><em>واتخذ قرارك بوعي.</em></h2><p>الشارت، قراءة المؤشرات، ولجنة التحليل كلها في مكان واحد. ابدأ باستكشاف البيانات التجريبية.</p><button type="button" className="button-primary hero-button" onClick={() => setActiveTab('chart')}>انتقل إلى الشارت <ArrowLeft size={17} /></button></div><div className="hero-graphic" aria-hidden="true"><div className="hero-orbit orbit-one" /><div className="hero-orbit orbit-two" /><div className="hero-chart-icon"><CandlestickChart size={53} strokeWidth={1.3} /></div><span className="hero-floating one"><Activity size={19} /></span><span className="hero-floating two"><Sparkles size={17} /></span></div></div>
      <div className="strip-heading home-strip-heading"><div><span className="section-kicker">نظرة على الأسواق</span><span className="strip-subtitle">بيانات توضيحية</span></div><button type="button" className="text-link" onClick={() => setActiveTab('chart')}>عرض الشارت <ArrowLeft size={14} /></button></div>
      <AssetPicker />
      <div className="home-cards">
        <section className="panel overview-card"><span className="soft-icon teal"><Bot size={19} /></span><div><span>حالة الروبوت</span><strong>{status}</strong><p>{botState ? 'آخر حالة منشورة من البوت' : 'اربط مصدر البيانات للاطلاع على الحالة الفعلية.'}</p></div><button type="button" className="icon-button" aria-label="عرض حالة الروبوت" onClick={() => setActiveTab('bot')}><ArrowLeft size={17} /></button></section>
        <section className="panel overview-card"><span className="soft-icon"><Activity size={19} /></span><div><span>صفقات المحاكاة</span><strong>{practicePositions.length} صفقات</strong><p>أمثلة محلية في هذه الجلسة، وليست مراكز الوسيط.</p></div><button type="button" className="icon-button" aria-label="عرض الصفقات" onClick={() => setActiveTab('chart')}><ArrowLeft size={17} /></button></section>
      </div>
      <div className="notice-bar"><ShieldCheck size={18} /><span><strong>التجربة أولاً.</strong> الأسعار والصفقات التوضيحية لا تمثل سوقاً مباشراً، والتداول بأموال حقيقية معطّل.</span></div>
    </div>
  );
}
