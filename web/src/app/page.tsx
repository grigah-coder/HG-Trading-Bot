'use client';

import BottomNav from '@/components/BottomNav';
import AssetPicker from '@/components/AssetPicker';
import HomeView from '@/components/HomeView';
import TradesView from '@/components/TradesView';
import ChartView from '@/components/ChartView';
import BotView from '@/components/BotView';
import PanelsView from '@/components/PanelsView';
import { AppStateProvider, useAppState } from '@/lib/store';

export default function HomePage() {
  return (
    <AppStateProvider>
      <Shell />
    </AppStateProvider>
  );
}

function Shell() {
  const { activeTab } = useAppState();

  return (
    <div className="app-shell">
      <header className="app-header">
        <div className="app-title">
          HG Trading
          <small>لوحة التداول</small>
        </div>
        <div className="dim" style={{ fontSize: 11 }}>TESTNET</div>
      </header>

      {/* Asset picker is global — switching it here filters every view. */}
      <AssetPicker />

      <main className="app-content">
        {activeTab === 'home' && <HomeView />}
        {activeTab === 'trades' && <TradesView />}
        {activeTab === 'chart' && <ChartView />}
        {activeTab === 'bot' && <BotView />}
        {activeTab === 'panels' && <PanelsView />}
      </main>

      <BottomNav />
    </div>
  );
}
