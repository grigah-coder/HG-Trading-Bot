'use client';

/**
 * Shared application state for the HG Trading Bot web app.
 *
 * A single React context holds the cross-view state the UI needs to stay
 * coherent: the active asset filter, the active bottom-nav tab, and the
 * active sub-tabs for Trades and Panels. Keeping this in one store means
 * switching assets on one view instantly filters every other view.
 */

import { createContext, useContext, useMemo, useState } from 'react';
import type {
  AssetId,
  PanelsSubTab,
  TabId,
  TradesSubTab,
} from './types';

interface AppState {
  activeAsset: AssetId;
  setActiveAsset: (asset: AssetId) => void;

  activeTab: TabId;
  setActiveTab: (tab: TabId) => void;

  tradesSubTab: TradesSubTab;
  setTradesSubTab: (sub: TradesSubTab) => void;

  panelsSubTab: PanelsSubTab;
  setPanelsSubTab: (sub: PanelsSubTab) => void;
}

const AppStateContext = createContext<AppState | null>(null);

export function AppStateProvider({ children }: { children: React.ReactNode }) {
  const [activeAsset, setActiveAsset] = useState<AssetId>('all');
  const [activeTab, setActiveTab] = useState<TabId>('home');
  const [tradesSubTab, setTradesSubTab] = useState<TradesSubTab>('results');
  const [panelsSubTab, setPanelsSubTab] = useState<PanelsSubTab>('training');

  const value = useMemo<AppState>(
    () => ({
      activeAsset,
      setActiveAsset,
      activeTab,
      setActiveTab,
      tradesSubTab,
      setTradesSubTab,
      panelsSubTab,
      setPanelsSubTab,
    }),
    [activeAsset, activeTab, tradesSubTab, panelsSubTab],
  );

  return <AppStateContext.Provider value={value}>{children}</AppStateContext.Provider>;
}

export function useAppState(): AppState {
  const ctx = useContext(AppStateContext);
  if (!ctx) {
    throw new Error('useAppState must be used within an AppStateProvider');
  }
  return ctx;
}
