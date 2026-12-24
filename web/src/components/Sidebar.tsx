'use client';

import { ArrowUpRight, CircleHelp, ShieldCheck } from 'lucide-react';
import { useAppState } from '@/lib/store';
import { NAV_ITEMS } from './BottomNav';

export function Brand({ compact = false }: { compact?: boolean }) {
  return (
    <div className={`brand ${compact ? 'brand-compact' : ''}`} dir="ltr">
      <span className="brand-mark" aria-hidden="true">
        <svg width="25" height="25" viewBox="0 0 25 25" fill="none"><path d="M3 17.5 8.5 12l3.3 3.3L20.8 6" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"/><path d="M15.8 6h5v5" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"/></svg>
      </span>
      <span className="brand-copy"><strong>HG<span>.</span>TRADING</strong><small>YOUR TRADING WORKSPACE</small></span>
    </div>
  );
}

export default function Sidebar() {
  const { activeTab, setActiveTab } = useAppState();
  return (
    <aside className="sidebar">
      <Brand />
      <div className="side-caption">القائمة الرئيسية</div>
      <nav className="side-nav" aria-label="القائمة الرئيسية">
        {NAV_ITEMS.map(({ id, label, Icon }) => (
          <button key={id} type="button" className={`side-link ${activeTab === id ? 'active' : ''}`}
            onClick={() => { setActiveTab(id); window.scrollTo({ top: 0, behavior: 'smooth' }); }}
            aria-current={activeTab === id ? 'page' : undefined}>
            <Icon size={19} strokeWidth={1.8} /><span>{label}</span>
            {activeTab === id && <span className="side-active-dot" />}
          </button>
        ))}
      </nav>
      <div className="sidebar-bottom">
        <div className="sidebar-help">
          <div className="sidebar-help-icon"><ShieldCheck size={20} /></div>
          <strong>تداول بوعي</strong>
          <p>مساحة للتجربة والمتابعة. التداول الحقيقي غير مفعّل.</p>
          <button type="button" onClick={() => setActiveTab('bot')}>إعدادات الأمان <ArrowUpRight size={14} /></button>
        </div>
        <div className="sidebar-foot"><CircleHelp size={16} /><span>صُمّم لتتداول بوضوح</span><small>V 2.0</small></div>
      </div>
    </aside>
  );
}
