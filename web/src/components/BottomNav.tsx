'use client';

import { useAppState } from '@/lib/store';
import type { TabId } from '@/lib/types';
import {
  BotIcon,
  ChartIcon,
  HomeIcon,
  PanelsIcon,
  TradesIcon,
} from './icons';

const TABS: ReadonlyArray<{ id: TabId; label: string; Icon: typeof HomeIcon }> = [
  { id: 'home', label: 'الرئيسية', Icon: HomeIcon },
  { id: 'trades', label: 'الصفقات', Icon: TradesIcon },
  { id: 'chart', label: 'الرسم', Icon: ChartIcon },
  { id: 'bot', label: 'البوت', Icon: BotIcon },
  { id: 'panels', label: 'اللوحات', Icon: PanelsIcon },
];

export default function BottomNav() {
  const { activeTab, setActiveTab } = useAppState();

  return (
    <nav className="bottom-nav" aria-label="التنقل الرئيسي">
      {TABS.map(({ id, label, Icon }) => {
        const isActive = activeTab === id;
        return (
          <button
            key={id}
            type="button"
            className={`nav-item ${isActive ? 'active' : ''}`}
            onClick={() => setActiveTab(id)}
            aria-current={isActive ? 'page' : undefined}
            aria-label={label}
          >
            <Icon />
            <span>{label}</span>
          </button>
        );
      })}
    </nav>
  );
}
