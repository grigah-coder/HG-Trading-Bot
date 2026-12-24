'use client';

import { useEffect, useState } from 'react';
import { fetchBotState, type BotState } from '@/lib/api';
import { formatNumber } from '@/lib/format';

/** Bot control & status view (start/stop/pause, committee toggle). */
export default function BotView() {
  const [state, setState] = useState<BotState | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    fetchBotState()
      .then((s) => {
        if (active) setState(s);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const running = state?.running ?? true;
  const stale = state?.dataStale ?? false;

  return (
    <div>
      <div className="card">
        <div className="card-title">البوت</div>
        <div className="kpi-strip">
          <div className="kpi">
            <div className="kpi-label">الوضع</div>
            <div className="kpi-value" style={{ fontSize: 14 }}>
              {loading ? 'جارٍ التحميل…' : running ? 'قيد التشغيل' : 'متوقف'}
            </div>
          </div>
          <div className="kpi">
            <div className="kpi-label">الوسيط</div>
            <div className="kpi-value" style={{ fontSize: 14 }}>
              {state?.broker || 'binance'}
            </div>
          </div>
          <div className="kpi">
            <div className="kpi-label">الوضع التجريبي</div>
            <div className="kpi-value" style={{ fontSize: 14 }}>
              {state?.mode || 'paper'}
            </div>
          </div>
        </div>
        <div className="notice">
          عناصر التحكم (بدء/إيقاف/إيقاف مؤقت، وتبديل لجنة التحليل) تتطلب
          توصيل الـ API الخاص بالبوت. عند التفعيل، ستظهر هنا أزرار التحكم
          المباشرة.
        </div>
      </div>

      <div className="section-head">المراقبة الآنية</div>
      <div className="card">
        <div className="card-title">
          الحالة العامة{' '}
          {state?.updatedAt && (
            <span className="dim" style={{ fontSize: 12, fontWeight: 400 }}>
              آخر تحديث: {new Date(state.updatedAt).toLocaleString('ar-EG')}
            </span>
          )}
        </div>
        <div className="trade-price-line">
          <span>رصيد الحساب</span>
          <span>{state?.balance != null ? formatNumber(state.balance) : '—'}</span>
        </div>
        <div className="trade-price-line">
          <span>الأموال المتاحة</span>
          <span>
            {state?.freeMargin != null ? formatNumber(state.freeMargin) : '—'}
          </span>
        </div>
        <div className="trade-price-line">
          <span>صافي القيمة</span>
          <span>{state ? formatNumber(state.equity) : '—'}</span>
        </div>
        <div className="trade-price-line">
          <span>المراكز المفتوحة</span>
          <span>{state?.openPositions ?? '—'}</span>
        </div>
        <div className="trade-price-line">
          <span>آخر دورة</span>
          <span>{state?.lastIteration ?? '—'}</span>
        </div>
        <div className="trade-price-line">
          <span>حالة البيانات</span>
          <span className={stale ? 'dim warn-text' : 'dim'}>
            {loading ? 'جارٍ التحميل…' : stale ? 'قديمة' : 'حديثة'}
          </span>
        </div>
        <div className="trade-price-line">
          <span>آخر إشارة</span>
          <span className="dim">
            {state?.lastSignal || 'لا توجد إشارة'}
          </span>
        </div>
        <div className="trade-price-line">
          <span>آخر قرار</span>
          <span className="dim">
            {state?.lastDecision || 'لا يوجد قرار'}
          </span>
        </div>
        {state?.circuitBreaker && (
          <div className="trade-price-line">
            <span>قاطع الدائرة</span>
            <span className="warn-text">متفعل</span>
          </div>
        )}
      </div>
    </div>
  );
}
