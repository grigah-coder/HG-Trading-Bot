'use client';

import { Bot, CandlestickChart, Home, List, Scale } from 'lucide-react';
import { useAppState } from '@/lib/store';
import type { TabId } from '@/lib/types';

export const NAV_ITEMS = [
  { id: 'home' as TabId, label: 'الرئيسية', Icon: Home },
  { id: 'trades' as TabId, label: 'الصفقات', Icon: List },
  { id: 'chart' as TabId, label: 'الشارت', Icon: CandlestickChart },
  { id: 'bot' as TabId, label: 'الروبوت', Icon: Bot },
  { id: 'panels' as TabId, label: 'اللجان', Icon: Scale },
];

export default function BottomNav() {
  const { activeTab, setActiveTab } = useAppState();
  return (
    <nav className="bottom-nav" aria-label="التنقل الرئيسي">
      {NAV_ITEMS.map(({ id, label, Icon }) => (
        <button key={id} type="button" className={`nav-item ${activeTab === id ? 'active' : ''}`}
          onClick={() => { setActiveTab(id); window.scrollTo({ top: 0, behavior: 'smooth' }); }}
          aria-current={activeTab === id ? 'page' : undefined}>
          <Icon size={22} strokeWidth={1.8} /><span>{label}</span>
        </button>
      ))}
    </nav>
  );
}
