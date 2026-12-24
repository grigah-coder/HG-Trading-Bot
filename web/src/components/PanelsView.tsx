'use client';

import { useEffect, useState } from 'react';
import { useAppState } from '@/lib/store';
import {
  fetchPerformance,
  fetchTraining,
  triggerTraining,
} from '@/lib/api';
import type {
  PanelsSubTab,
  PerformanceSummary,
  TrainingCounters,
  TrainingObjective,
  TrainingResponse,
  TrainingRun,
} from '@/lib/types';
import { OBJECTIVES } from '@/lib/types';
import { formatNumber, formatPct, formatPctValue } from '@/lib/format';

const SUB_TABS: ReadonlyArray<{ id: PanelsSubTab; label: string }> = [
  { id: 'performance', label: 'الأداء' },
  { id: 'training', label: 'التدريب' },
  { id: 'manager', label: 'المدير' },
  { id: 'members', label: 'الأعضاء' },
  { id: 'patterns', label: 'الأنماط' },
];

const VERDICT_LABEL: Record<TrainingRun['verdict'], string> = {
  matured: 'ناضج',
  cooldown: 'فترة راحة',
  ready: 'جاهز',
  running: 'قيد التشغيل',
  stale: 'بالتقادم',
};

export default function PanelsView() {
  const { panelsSubTab, setPanelsSubTab } = useAppState();

  return (
    <div>
      <div className="sub-tabs">
        {SUB_TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            className={`sub-tab ${panelsSubTab === t.id ? 'active' : ''}`}
            onClick={() => setPanelsSubTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </div>

      {panelsSubTab === 'performance' && <PerformancePanel />}
      {panelsSubTab === 'training' && <TrainingPanel />}
      {panelsSubTab === 'manager' && <ManagerPanel />}
      {panelsSubTab === 'members' && <MembersPanel />}
      {panelsSubTab === 'patterns' && <PatternsPanel />}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Performance
// ---------------------------------------------------------------------------

function PerformancePanel() {
  const [data, setData] = useState<PerformanceSummary | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchPerformance().then((s) => {
      if (!cancelled) setData(s);
    });
    return () => {
      cancelled = true;
    };
  }, []);

  if (!data) return <div className="empty-state">جاري التحميل…</div>;

  return (
    <div className="card">
      <div className="card-title">
        <span>ملخص الأداء</span>
        {!data.simulated && <span className="verified-tag ok">موثّق</span>}
        {data.simulated && <span className="verified-tag">غير موثّق</span>}
      </div>
      <div className="kpi-strip">
        <div className="kpi">
          <div className="kpi-label">العائد الكلي</div>
          <div
            className={`kpi-value ${data.totalReturnPct > 0 ? 'profit' : 'loss'}`}
          >
            {formatPctValue(data.totalReturnPct)}
          </div>
        </div>
        <div className="kpi">
          <div className="kpi-label">نسبة الفوز</div>
          <div className="kpi-value">{formatPctValue(data.winRate)}</div>
        </div>
        <div className="kpi">
          <div className="kpi-label">عدد الصفقات</div>
          <div className="kpi-value">{data.tradeCount}</div>
        </div>
      </div>
      <div className="trade-price-line" style={{ marginTop: 8 }}>
        <span className="dim">أقصى تراجع</span>
        <span className="loss">{formatPctValue(data.maxDrawdownPct)}</span>
      </div>
      {data.simulated && (
        <div className="notice">
          المؤشرات هنا مستندة إلى محاكاة/اختبار رجعي وليست موثّقة بواسطة
          صفقات الوسيط. لا تعدّ دليلاً على ربحية الاستراتيجية.
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Training
// ---------------------------------------------------------------------------

function TrainingPanel() {
  const [data, setData] = useState<TrainingResponse | null>(null);
  const [objective, setObjective] = useState<TrainingObjective>('balanced');
  const [triggering, setTriggering] = useState(false);
  const [triggerMsg, setTriggerMsg] = useState<string | null>(null);

  const refresh = () => {
    fetchTraining().then(setData);
  };

  useEffect(() => {
    refresh();
  }, []);

  const onTrain = async () => {
    setTriggering(true);
    setTriggerMsg(null);
    // Dev auth token stub — real deployment injects from session.
    const result = await triggerTraining(objective, 'dev-training-token');
    setTriggerMsg(result.message);
    setTriggering(false);
    if (result.ok) refresh();
  };

  const run = data?.run ?? null;
  const counters: TrainingCounters = data?.counters ?? {
    learnedHours: 0,
    pendingOutcomeHours: 0,
    includedUserTrades: 0,
  };

  return (
    <div>
      <div className="card">
        <div className="card-title">
          <span>حالة التدريب</span>
          {run && (
            <span className={`badge ${run.verdict}`}>
              {VERDICT_LABEL[run.verdict]}
            </span>
          )}
        </div>

        {run && (
          <div className="training-verdict-row">
            <div>
              <div className="dim" style={{ fontSize: 11 }}>
                الدقة الحالية
              </div>
              <div style={{ fontSize: 20, fontWeight: 800 }}>
                {formatPct(run.accuracy)}
              </div>
            </div>
            <div style={{ textAlign: 'right' }}>
              <div className="dim" style={{ fontSize: 11 }}>نقطة التعادل</div>
              <div style={{ fontSize: 16, fontWeight: 700, color: 'var(--warn)' }}>
                {formatPct(run.breakeven)}
              </div>
            </div>
          </div>
        )}

        {/* Objective selector */}
        <div className="objective-select">
          {OBJECTIVES.map((o) => (
            <button
              key={o.id}
              type="button"
              className={`objective-btn ${objective === o.id ? 'active' : ''}`}
              onClick={() => setObjective(o.id)}
            >
              {o.label}
            </button>
          ))}
        </div>

        {/* Accuracy bars with breakeven reference line */}
        <div className="card-title" style={{ marginBottom: 8 }}>
          <span>دقة الفريق</span>
          {run?.simulated && <span className="verified-tag">غير موثّق</span>}
        </div>
        {(data?.bars ?? []).map((bar) => (
          <AccuracyBarRow key={bar.id} label={bar.label} accuracy={bar.accuracy} breakeven={bar.breakeven} simulated={bar.simulated} />
        ))}

        {/* Counters */}
        <div className="counter-grid">
          <div className="counter">
            <div className="counter-val">{formatNumber(counters.learnedHours, 0)}</div>
            <div className="counter-label">ساعات تعلّم</div>
          </div>
          <div className="counter">
            <div className="counter-val">{formatNumber(counters.pendingOutcomeHours, 0)}</div>
            <div className="counter-label">ساعات معلّقة</div>
          </div>
          <div className="counter">
            <div className="counter-val">{formatNumber(counters.includedUserTrades, 0)}</div>
            <div className="counter-label">صفقات المستخدم</div>
          </div>
        </div>

        {/* Pause/resume notice on manual trades/exits */}
        {run?.pausedAt && (
          <div className="notice">
            تم إيقاف التدريب مؤقتاً بعد صفقة/خروج يدويّ بتاريخ{' '}
            {new Date(run.pausedAt).toLocaleDateString('ar-EG')}. يعود التدريب
            تلقائياً بعد انتهاء فترة الراحة.
          </div>
        )}

        <button
          type="button"
          className="btn-primary"
          style={{ marginTop: 14 }}
          onClick={onTrain}
          disabled={triggering}
        >
          {triggering ? 'جاري البدء…' : 'تدريب الفريق الآن'}
        </button>

        {triggerMsg && <div className="notice">{triggerMsg}</div>}

        {run?.simulated && (
          <div className="notice">
            المؤشرات المستندة إلى محاكاة/اختبار رجعي موضّحة بـ«غير موثّق» ما لم
            تدعمها executions broker فعلية.
          </div>
        )}
      </div>
    </div>
  );
}

function AccuracyBarRow({
  label,
  accuracy,
  breakeven,
  simulated,
}: {
  label: string;
  accuracy: number;
  breakeven: number;
  simulated: boolean;
}) {
  // Clamp to 0..1 for the track; breakeven may sit outside — clamp for display.
  const pct = Math.max(0, Math.min(1, accuracy));
  const be = Math.max(0, Math.min(1, breakeven));

  return (
    <div className="accuracy-bar-row">
      <div className="accuracy-bar-label">{label}</div>
      <div className="accuracy-track">
        <div
          className="accuracy-fill"
          style={{ left: 0, width: `${pct * 100}%` }}
        />
        <div className="accuracy-breakeven" style={{ left: `${be * 100}%` }} />
      </div>
      <div className="accuracy-value">{formatPct(accuracy)}</div>
      {simulated && <span className="verified-tag">غير موثّق</span>}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Manager / Members / Patterns (placeholder panels)
// ---------------------------------------------------------------------------

function ManagerPanel() {
  return (
    <div className="card">
      <div className="card-title">المدير</div>
      <div className="placeholder-card">
        <div className="muted">إدارة الفريق وصلاحياته ستتوفر في إصدار قادم.</div>
      </div>
    </div>
  );
}

function MembersPanel() {
  const members = [
    { name: 'تحليل المتحرك', role: 'MA' },
    { name: 'الزخم', role: 'Momentum' },
    { name: 'التقلب', role: 'Volatility' },
    { name: 'المؤشر الإحساسي', role: 'Sentiment' },
  ];
  return (
    <div className="card">
      <div className="card-title">أعضاء الفريق</div>
      {members.map((m) => (
        <div className="trade-row" key={m.role}>
          <div className="trade-asset">
            <div className="trade-asset-label">{m.name}</div>
            <div className="trade-asset-sym">{m.role}</div>
          </div>
          <div className="trade-details">
            <div className="trade-meta">
              <span className="trade-source-badge bot">عضو</span>
            </div>
          </div>
        </div>
      ))}
    </div>
  );
}

function PatternsPanel() {
  return (
    <div className="card">
      <div className="card-title">الأنماط</div>
      <div className="placeholder-card">
        <div className="muted">كشف الأنماط وتجميعها سيتوفر في إصدار قادم.</div>
      </div>
    </div>
  );
}
