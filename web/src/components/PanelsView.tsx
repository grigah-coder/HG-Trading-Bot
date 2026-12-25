'use client';

import { useEffect, useState } from 'react';
import { ArrowLeft, BookOpen, Bot, ChevronLeft, CircleHelp, LockKeyhole, Scale, ShieldCheck, Sparkles, Users } from 'lucide-react';
import { useAppState } from '@/lib/store';
import { fetchPerformance, fetchTraining } from '@/lib/api';
import type { PanelsSubTab, PerformanceSummary, TrainingResponse } from '@/lib/types';
import { formatPct, formatPctValue } from '@/lib/format';
import Dialog from './Dialog';

const TABS: Array<{ id: PanelsSubTab; label: string }> = [
  { id: 'patterns', label: 'الأنماط' }, { id: 'manager', label: 'جلسة اللجنة' },
  { id: 'members', label: 'الأعضاء' }, { id: 'performance', label: 'الأداء' }, { id: 'training', label: 'التدريب' },
];
type Category = 'all' | 'reversal' | 'continuation' | 'triangle';
type Pattern = { id: string; name: string; direction: 'bull' | 'bear' | 'neutral'; category: Category; line: number[]; description: string };
const PATTERNS: Pattern[] = [
  { id: 'head', name: 'رأس وكتفين', direction: 'bear', category: 'reversal', line: [0.56, 0.32, 0.62, 0.08, 0.62, 0.34, 0.67], description: 'نموذج انعكاسي محتمل يتكوّن من قمة وسطى أعلى بين قمتين، مع خط رقبة يربط القيعان.' },
  { id: 'inverse-head', name: 'رأس وكتفين مقلوب', direction: 'bull', category: 'reversal', line: [0.38, 0.68, 0.38, 0.9, 0.38, 0.7, 0.34], description: 'نسخة مقلوبة من الرأس والكتفين قد تشير إلى انعكاس صاعد بعد اتجاه هابط.' },
  { id: 'double-top', name: 'قمة مزدوجة', direction: 'bear', category: 'reversal', line: [0.7, 0.22, 0.68, 0.2, 0.67, 0.75], description: 'قمتان متقاربتان قرب مستوى مقاومة؛ كسر القاع بينهما يُستخدم للتأكيد عند بعض المتداولين.' },
  { id: 'double-bottom', name: 'قاع مزدوج', direction: 'bull', category: 'reversal', line: [0.3, 0.78, 0.34, 0.8, 0.32, 0.2], description: 'قاعان متقاربان قرب مستوى دعم؛ تجاوز القمة بينهما قد يؤكد النموذج.' },
  { id: 'flag', name: 'علم صاعد', direction: 'bull', category: 'continuation', line: [0.85, 0.3, 0.35, 0.48, 0.38, 0.51, 0.18], description: 'حركة قوية تليها منطقة تماسك مائلة قبل استمرار محتمل للاتجاه.' },
  { id: 'channel', name: 'قناة هابطة', direction: 'bear', category: 'continuation', line: [0.15, 0.43, 0.3, 0.58, 0.46, 0.73, 0.62], description: 'قمم وقيعان هابطة داخل قناة. قد تستمر الحركة أو تنعكس عند كسر حدود القناة.' },
  { id: 'ascending', name: 'مثلث صاعد', direction: 'bull', category: 'triangle', line: [0.8, 0.25, 0.68, 0.25, 0.55, 0.25, 0.42], description: 'مقاومة أفقية مع قيعان صاعدة؛ يراقب المتداولون الاختراق بدلاً من افتراضه.' },
  { id: 'wedge', name: 'وتد هابط', direction: 'bull', category: 'triangle', line: [0.2, 0.52, 0.35, 0.68, 0.52, 0.76, 0.62], description: 'خطا اتجاه هابطان متقاربان قد يسبقان انعكاساً، لكن التأكيد وإدارة المخاطر ضروريان.' },
];
const CATEGORIES: Array<{ id: Category; label: string }> = [{ id: 'all', label: 'الكل' }, { id: 'reversal', label: 'انعكاس' }, { id: 'continuation', label: 'استمرار' }, { id: 'triangle', label: 'أوتاد ومثلثات' }];

function PatternGraphic({ pattern }: { pattern: Pattern }) {
  const width = 260, height = 120;
  const points = pattern.line.map((value, i) => [12 + i * (236 / (pattern.line.length - 1)), 9 + value * 88]);
  const valueAt = (position: number) => {
    const scaled = position * (pattern.line.length - 1);
    const index = Math.min(pattern.line.length - 2, Math.floor(scaled));
    return pattern.line[index] + (pattern.line[index + 1] - pattern.line[index]) * (scaled - index);
  };
  const candles = Array.from({ length: 34 }, (_, i) => {
    const base = 9 + valueAt(i / 33) * 88;
    const wobble = Math.sin(i * 3.7 + pattern.id.length) * 5;
    const open = base + wobble;
    const close = base + Math.sin(i * 2.4 + 1) * 6;
    return { x: 8 + i * 7.2, open, close, high: Math.min(open, close) - 3 - (i % 3), low: Math.max(open, close) + 3 + (i % 4) };
  });
  return <svg className="pattern-graphic" viewBox={`0 0 ${width} ${height}`} aria-hidden="true"><line x1="0" y1="104" x2="260" y2="104" stroke="#273138" strokeWidth="0.6" />{candles.map((c, i) => { const color = c.close < c.open ? '#4d9dec' : '#e66e74'; return <g key={i}><line x1={c.x} x2={c.x} y1={c.high} y2={c.low} stroke={color} strokeWidth="1" /><rect x={c.x - 2} y={Math.min(c.open, c.close)} width="4" height={Math.max(2, Math.abs(c.open - c.close))} rx="0.5" fill={color} /></g>; })}<polyline points={points.map((p) => p.join(',')).join(' ')} fill="none" stroke="#e7f0f0" strokeWidth="1.5" strokeLinejoin="round" opacity="0.9" /></svg>;
}

export default function PanelsView() {
  const { panelsSubTab, setPanelsSubTab } = useAppState();
  return <div className="page simple-page panels-page">
    <div className="page-heading"><div><div className="eyebrow"><span /> فريق التحليل</div><h1>اللجان والأنماط<span className="heading-wave">.</span></h1><p>تعرّف على طريقة عمل الفريق واستكشف أشكال السوق.</p></div><span className="demo-outline"><BookOpen size={15} /> مساحة التعلّم</span></div>
    <div className="panel-tabs" role="tablist" aria-label="أقسام اللجان">{TABS.map((tab) => <button key={tab.id} type="button" role="tab" aria-selected={panelsSubTab === tab.id} className={panelsSubTab === tab.id ? 'active' : ''} onClick={() => setPanelsSubTab(tab.id)}>{tab.label}</button>)}</div>
    {panelsSubTab === 'patterns' && <PatternsPanel />}
    {panelsSubTab === 'manager' && <ManagerPanel />}
    {panelsSubTab === 'members' && <MembersPanel />}
    {panelsSubTab === 'performance' && <PerformancePanel />}
    {panelsSubTab === 'training' && <TrainingPanel />}
  </div>;
}

function PatternsPanel() {
  const [category, setCategory] = useState<Category>('all');
  const [selected, setSelected] = useState<Pattern | null>(null);
  const shown = PATTERNS.filter((pattern) => category === 'all' || pattern.category === category);
  return <>
    <div className="library-heading"><div><div className="panel-title-row"><h2>مكتبة الأنماط</h2><span className="count-chip">{PATTERNS.length}</span></div><p>رسومات تعليمية للتعرّف على أنماط الشارت الشائعة، وليست أنماطاً مكتشفة الآن.</p></div><span className="example-badge">أمثلة توضيحية</span></div>
    <div className="category-filters" role="group" aria-label="نوع النمط">{CATEGORIES.map((item) => <button key={item.id} type="button" className={category === item.id ? 'active' : ''} onClick={() => setCategory(item.id)}>{item.label}</button>)}</div>
    <div className="pattern-grid">{shown.map((pattern) => <button key={pattern.id} type="button" className="pattern-card panel" onClick={() => setSelected(pattern)}><PatternGraphic pattern={pattern} /><div className="pattern-card-content"><div><h3>{pattern.name}</h3><span className={pattern.direction === 'bull' ? 'buy-text' : pattern.direction === 'bear' ? 'sell-text' : 'dim'}>{pattern.direction === 'bull' ? 'انعكاس صاعد محتمل' : pattern.direction === 'bear' ? 'اتجاه هابط محتمل' : 'محايد'}</span></div><span className="pattern-arrow"><ChevronLeft size={16} /></span></div></button>)}</div>
    <div className="notice-bar"><CircleHelp size={17} /><span>الأنماط لا تضمن النتيجة. انتظر التأكيد واستخدم دائماً إدارة مخاطر مناسبة.</span></div>
    {selected && <Dialog title={selected.name} onClose={() => setSelected(null)}><div className="pattern-dialog-graphic"><PatternGraphic pattern={selected} /></div><p className="dialog-copy">{selected.description}</p><div className="dialog-warning"><CircleHelp size={17} /> هذا مثال تعليمي وليس إشارة مكتشفة أو توصية استثمارية.</div><div className="dialog-actions"><button type="button" className="button-primary" onClick={() => setSelected(null)}>فهمت</button></div></Dialog>}
  </>;
}

function ManagerPanel() {
  const { botState, setActiveTab } = useAppState();
  return <div className="panel manager-panel"><div className="panel-header"><div className="panel-heading-icon"><span className="soft-icon"><Scale size={20} /></span><div><h2>كيف تقرر اللجنة؟</h2><p>أربعة محللين، وقرار واحد يمر عبر إدارة المخاطر.</p></div></div><span className="example-badge">آلية العمل</span></div><div className="committee-steps"><div><span>01</span><strong>قراءة السوق</strong><p>يحلل الفريق حدود بولينجر والزخم والتقلب والأخبار المتاحة.</p></div><div><span>02</span><strong>قرار اللجنة</strong><p>يقيّم المدير الآلي القراءات أو يستخدم التصويت الاحتياطي.</p></div><div><span>03</span><strong>فحص المخاطر</strong><p>لا يُسمح بالدخول قبل موافقة محرك المخاطر المستقل.</p></div></div><div className="last-decision"><span><Bot size={18} /> آخر قرار منشور</span><strong>{botState?.lastDecision || 'لا توجد بيانات متصلة بعد'}</strong></div><div className="notice-bar subtle"><ShieldCheck size={17} /><span>عند فشل اللجنة تُمنع المداخل الجديدة، وتبقى المخارج الوقائية ممكنة.</span></div><button type="button" className="button-secondary manager-link" onClick={() => setActiveTab('bot')}>عرض حالة الروبوت <ArrowLeft size={16} /></button></div>;
}

function MembersPanel() {
  const members = [
    { name: 'محلل بولينجر', role: 'BOLLINGER', description: 'يراقب تطرف السعر خارج حدود بولينجر مع مؤشر القوة النسبية (إعدادات الارتداد).' },
    { name: 'محلل الزخم', role: 'MOMENTUM', description: 'يقرأ مؤشر القوة النسبية وحركة MACD.' },
    { name: 'محلل التقلب', role: 'ATR', description: 'يقيس ضغط التقلب أو اتساعه مقارنة بمتوسطه (سياق مخاطر بلا اتجاه).' },
    { name: 'محلل الأخبار', role: 'SENTIMENT', description: 'يفحص معنويات الأخبار عند توفر المصدر.' },
  ];
  return <div className="members-grid">{members.map((member, index) => <div className="panel member-card" key={member.role}><span className="member-avatar">{index === 0 ? <ActivityIcon /> : index === 1 ? <Sparkles size={21} /> : index === 2 ? <Scale size={21} /> : <BookOpen size={21} />}</span><span className="member-role">{member.role}</span><h3>{member.name}</h3><p>{member.description}</p><span className="member-foot"><Users size={14} /> عضو في لجنة التحليل</span></div>)}</div>;
}
function ActivityIcon() { return <span style={{ fontSize: 22 }}>⌁</span>; }

function PerformancePanel() {
  const [data, setData] = useState<PerformanceSummary | null>(null);
  useEffect(() => { let mounted = true; fetchPerformance().then((result) => { if (mounted) setData(result); }); return () => { mounted = false; }; }, []);
  return <div className="panel performance-panel"><div className="panel-header"><div><h2>ملخص الأداء</h2><p>مؤشرات السجلات المنشورة</p></div>{data?.source === 'demo' && <span className="example-badge">بيانات توضيحية</span>}{data?.source === 'unavailable' && <span className="example-badge">مصدر البيانات غير متاح</span>}</div><div className="performance-grid"><div><span>نسبة النتائج الموجبة</span><strong>{data?.winRate != null ? formatPctValue(data.winRate) : '—'}</strong></div><div><span>عدد سجلات الدخل / الوسيط</span><strong>{data?.tradeCount ?? '—'}</strong></div><div><span>العائد الكلي</span><strong>—</strong></div><div><span>أقصى تراجع</span><strong>—</strong></div></div><div className="notice-bar subtle"><CircleHelp size={17} /><span>لا تتوفر سلسلة قيمة الحساب المطلوبة لحساب العائد والتراجع؛ لذلك لا نعرض أرقاماً تقديرية.</span></div></div>;
}
function TrainingPanel() {
  const [data, setData] = useState<TrainingResponse | null>(null);
  useEffect(() => { let mounted = true; fetchTraining().then((result) => { if (mounted) setData(result); }); return () => { mounted = false; }; }, []);
  return <div className="panel training-panel"><div className="panel-header"><div><h2>تدريب الفريق</h2><p>متابعة تقييمات الفريق عند توصيل خدمة التدريب</p></div><span className="example-badge">مثال توضيحي</span></div><div className="training-example">{data?.bars.map((bar) => <div className="training-row" key={bar.id}><span>{bar.label}</span><div><i style={{ width: `${bar.accuracy * 100}%` }} /></div><strong dir="ltr">{formatPct(bar.accuracy, 0)}</strong></div>)}</div><div className="notice-bar subtle"><LockKeyhole size={17} /><span>خدمة التدريب غير متصلة؛ القيم أعلاه مثال فقط ولا يمكن بدء تدريب فعلي من الواجهة.</span></div><button type="button" className="button-secondary disabled-button" disabled>تدريب الفريق غير متاح حالياً</button></div>;
}
