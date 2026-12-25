'use client';

import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { fetchBotState, type BotState } from './api';
import type { AssetId, PanelsSubTab, SimulatedPosition, TabId, TradesSubTab } from './types';

interface AppState {
  activeAsset: AssetId;
  setActiveAsset: (asset: AssetId) => void;
  activeTab: TabId;
  setActiveTab: (tab: TabId) => void;
  tradesSubTab: TradesSubTab;
  setTradesSubTab: (sub: TradesSubTab) => void;
  panelsSubTab: PanelsSubTab;
  setPanelsSubTab: (sub: PanelsSubTab) => void;
  botState: BotState | null;
  botLoading: boolean;
  refreshBot: () => void;
  practicePositions: SimulatedPosition[];
  addPracticePosition: (position: SimulatedPosition) => void;
  closePracticePosition: (id: string) => void;
}

const AppStateContext = createContext<AppState | null>(null);

// These are examples in browser memory only, not positions at Binance.
const INITIAL_PRACTICE_POSITIONS: SimulatedPosition[] = [
  { id: 'example-btc', asset: 'btc', side: 'buy', quantity: 0.004, entryPrice: 49340.10 },
  { id: 'example-gold', asset: 'gold', side: 'sell', quantity: 0.1, entryPrice: 2655.27 },
];

export function AppStateProvider({ children }: { children: React.ReactNode }) {
  const [activeAsset, setActiveAsset] = useState<AssetId>('btc');
  const [activeTab, setActiveTab] = useState<TabId>('chart');
  const [tradesSubTab, setTradesSubTab] = useState<TradesSubTab>('results');
  const [panelsSubTab, setPanelsSubTab] = useState<PanelsSubTab>('patterns');
  const [botState, setBotState] = useState<BotState | null>(null);
  const [botLoading, setBotLoading] = useState(true);
  const [refreshCounter, setRefreshCounter] = useState(0);
  const [practicePositions, setPracticePositions] = useState(INITIAL_PRACTICE_POSITIONS);

  useEffect(() => {
    let mounted = true;
    const refresh = async () => {
      const next = await fetchBotState();
      if (mounted) {
        setBotState(next);
        setBotLoading(false);
      }
    };
    void refresh();
    const onAuthChange = () => {
      setBotLoading(true);
      void refresh();
    };
    window.addEventListener('hg-auth-changed', onAuthChange);
    const timer = window.setInterval(refresh, 30_000);
    return () => {
      mounted = false;
      window.clearInterval(timer);
      window.removeEventListener('hg-auth-changed', onAuthChange);
    };
  }, [refreshCounter]);

  const refreshBot = useCallback(() => setRefreshCounter((value) => value + 1), []);
  const addPracticePosition = useCallback((position: SimulatedPosition) => {
    setPracticePositions((positions) => positions.length >= 5 ? positions : [position, ...positions]);
  }, []);
  const closePracticePosition = useCallback((id: string) => {
    setPracticePositions((positions) => positions.filter((position) => position.id !== id));
  }, []);

  const value = useMemo<AppState>(() => ({
    activeAsset, setActiveAsset, activeTab, setActiveTab,
    tradesSubTab, setTradesSubTab, panelsSubTab, setPanelsSubTab,
    botState, botLoading, refreshBot,
    practicePositions, addPracticePosition, closePracticePosition,
  }), [activeAsset, activeTab, tradesSubTab, panelsSubTab, botState, botLoading, refreshBot, practicePositions, addPracticePosition, closePracticePosition]);

  return <AppStateContext.Provider value={value}>{children}</AppStateContext.Provider>;
}

export function useAppState(): AppState {
  const ctx = useContext(AppStateContext);
  if (!ctx) throw new Error('useAppState must be used within an AppStateProvider');
  return ctx;
}
