'use client';

import { Activity, Bot, CircleCheck, Clock3, Database, RefreshCw, ShieldCheck, ShieldOff } from 'lucide-react';
import { useAppState } from '@/lib/store';
import { formatNumber } from '@/lib/format';

export default function BotView() {
  const { botState: state, botLoading, refreshBot } = useAppState();
  const updated = state?.updatedAt ? Date.parse(state.updatedAt) : NaN;
  const age = Number.isFinite(updated) ? Date.now() - updated : Infinity;
  const stale = state ? state.dataStale || age < 0 || age > 120_000 : false;
  const status = botLoading ? 'جارٍ الاتصال…' : !state ? 'غير متصل' : stale ? 'بيانات قديمة' : state.circuitBreaker ? 'توقف وقائي' : state.running ? 'قيد التشغيل' : 'متوقف';
  return (
    <div className="page simple-page">
      <div className="page-heading"><div><div className="eyebrow"><span /> مساعد التداول</div><h1>الروبوت<span className="heading-wave">.</span></h1><p>راقب الحالة وأدوات الحماية من مكان واحد.</p></div><button type="button" className="button-ghost" onClick={refreshBot}><RefreshCw size={16} /> تحديث الحالة</button></div>
      <div className="bot-grid">
        <section className="panel bot-status-card"><div className="panel-header"><div className="panel-heading-icon"><span className="soft-icon teal"><Bot size={20} /></span><div><h2>حالة الروبوت</h2><p>معلومات منشورة من البوت</p></div></div><span className={`state-badge ${state && !stale && state.running && !state.circuitBreaker ? 'good' : ''}`}><i />{status}</span></div>
          <div className="bot-big-status"><span className="bot-avatar"><Bot size={34} /></span><div><span>حالة الاتصال</span><strong>{status}</strong><p>{!state ? 'لم تصلنا حالة فعلية من البوت بعد.' : stale ? 'آخر تحديث قديم، تحقق من تشغيل البوت والاتصال.' : 'تُحدّث البيانات كل 30 ثانية أثناء فتح الصفحة.'}</p></div></div>
          <div className="bot-data-grid"><div><span>الوضع</span><strong>{state?.mode || '—'}</strong></div><div><span>الوسيط</span><strong dir="ltr">{state?.broker || '—'}</strong></div><div><span>المراكز المفتوحة</span><strong>{state?.openPositions ?? '—'}</strong></div><div><span>آخر دورة</span><strong>{state?.lastIteration ?? '—'}</strong></div></div>
          <div className="updated-line"><Clock3 size={14} /> آخر تحديث: {state?.updatedAt && Number.isFinite(updated) ? new Date(updated).toLocaleString('ar-EG') : 'غير متاح'}</div>
        </section>
        <section className="panel account-panel"><div className="panel-header"><div><h2>الحساب التجريبي</h2><p>بيانات الحساب كما ينشرها البوت</p></div><span className="example-badge">TESTNET</span></div><div className="account-balance"><span>صافي قيمة الحساب</span><strong dir="ltr">{state?.equity != null ? `${formatNumber(state.equity)} $` : '—'}</strong></div><div className="account-line"><span>الرصيد</span><strong dir="ltr">{state?.balance != null ? `${formatNumber(state.balance)} $` : '—'}</strong></div><div className="account-line"><span>الهامش المتاح</span><strong dir="ltr">{state?.freeMargin != null ? `${formatNumber(state.freeMargin)} $` : '—'}</strong></div><div className="account-line"><span>قاطع المخاطر</span><strong>{!state ? 'غير معروف' : state.circuitBreaker ? 'مفعّل' : 'غير مفعّل'}</strong></div></section>
        <section className="panel protection-panel"><div className="panel-header"><div><h2>طبقات الحماية</h2><p>قواعد مدمجة في النظام</p></div><ShieldCheck className="teal-text" size={21} /></div><div className="protection-list"><div><CircleCheck size={18} /><span><strong>شبكة اختبار فقط</strong><small>التداول بأموال حقيقية معطّل في إعدادات البوت.</small></span></div><div><CircleCheck size={18} /><span><strong>محرك مخاطر مستقل</strong><small>الموافقة على الدخول تمر عبر حدود المخاطر.</small></span></div><div><CircleCheck size={18} /><span><strong>بيانات مكتملة</strong><small>يستبعد مزوّد Binance الشموع غير المغلقة وغير الصالحة.</small></span></div><div><CircleCheck size={18} /><span><strong>تعطّل آمن للجنة</strong><small>تُوقف المداخل عند تعذّر قرار اللجنة؛ تبقى المخارج ممكنة.</small></span></div></div></section>
        <section className="panel bot-activity-panel"><div className="panel-header"><div><h2>آخر نشاط</h2><p>من أحدث حالة متاحة</p></div><Activity className="muted-icon" size={19} /></div><div className="account-line"><span>آخر إشارة</span><strong className="activity-value">{state?.lastSignal || 'لا توجد بيانات'}</strong></div><div className="account-line"><span>آخر قرار</span><strong className="activity-value">{state?.lastDecision || 'لا توجد بيانات'}</strong></div><div className="notice-bar subtle"><Database size={17} /><span>أزرار تشغيل وإيقاف البوت غير متصلة بعد. لا يمكن إرسال أوامر من هذه الصفحة.</span></div><div className="notice-bar subtle"><ShieldOff size={17} /><span>نسخة البوت المرفقة توقف مداخل Binance حتى تتوفر حماية مؤكدة لدى الوسيط. راجع المراكز وأوامر الحماية مباشرةً لدى الوسيط.</span></div></section>
      </div>
    </div>
  );
}
