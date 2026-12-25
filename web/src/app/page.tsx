'use client';

import { RefreshCw, ShieldCheck } from 'lucide-react';
import BottomNav from '@/components/BottomNav';
import AuthGate from '@/components/AuthGate';
import Sidebar, { Brand } from '@/components/Sidebar';
import HomeView from '@/components/HomeView';
import TradesView from '@/components/TradesView';
import ChartView from '@/components/ChartView';
import BotView from '@/components/BotView';
import PanelsView from '@/components/PanelsView';
import { AppStateProvider, useAppState } from '@/lib/store';

export default function HomePage() {
  return <AppStateProvider><AuthGate><Shell /></AuthGate></AppStateProvider>;
}

const PAGE_NAMES = { home: 'الرئيسية', trades: 'الصفقات', chart: 'الشارت', bot: 'الروبوت', panels: 'اللجان' };

function Shell() {
  const { activeTab, botState, botLoading, refreshBot } = useAppState();
  const age = botState?.updatedAt ? Date.now() - Date.parse(botState.updatedAt) : Infinity;
  const stale = Boolean(botState && (!Number.isFinite(age) || age < 0 || age > 120_000 || botState.dataStale));
  const status = botLoading ? 'جارٍ الاتصال' : !botState ? 'البوت غير متصل' : stale ? 'بيانات البوت قديمة' : botState.circuitBreaker ? 'توقف وقائي' : botState.running ? 'البوت متصل' : 'البوت متوقف';
  const statusClass = botState && !stale && botState.running && !botState.circuitBreaker ? 'online' : 'offline';

  return (
    <div className="app-shell">
      <Sidebar />
      <div className="main-layout">
        <header className="topbar">
          <div className="topbar-location">
            <div className="mobile-brand"><Brand compact /></div>
            <span className="crumb-muted">مساحة العمل</span><span className="crumb-divider">/</span><strong>{PAGE_NAMES[activeTab]}</strong>
          </div>
          <div className="topbar-actions">
            <span className="testnet-pill"><ShieldCheck size={15} /> <span>حساب تجريبي</span><b>TESTNET</b></span>
            <span className={`connection-pill ${statusClass}`}><i />{status}</span>
            <button type="button" className="icon-button refresh-button" aria-label="تحديث حالة البوت" title="تحديث حالة البوت" onClick={refreshBot}><RefreshCw size={16} /></button>
          </div>
        </header>
        <main className="app-content">
          {activeTab === 'home' && <HomeView />}
          {activeTab === 'trades' && <TradesView />}
          {activeTab === 'chart' && <ChartView />}
          {activeTab === 'bot' && <BotView />}
          {activeTab === 'panels' && <PanelsView />}
        </main>
      </div>
      <BottomNav />
    </div>
  );
}
