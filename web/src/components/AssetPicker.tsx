'use client';

import { useAppState } from '@/lib/store';
import { ASSETS } from '@/lib/types';

/** Shared asset picker — the single control for `activeAsset` across views. */
export default function AssetPicker() {
  const { activeAsset, setActiveAsset } = useAppState();

  return (
    <div className="asset-picker" role="tablist" aria-label="اختيار الأصل">
      {ASSETS.map((asset) => (
        <button
          key={asset.id}
          type="button"
          role="tab"
          aria-selected={activeAsset === asset.id}
          className={`asset-chip ${activeAsset === asset.id ? 'active' : ''}`}
          onClick={() => setActiveAsset(asset.id)}
        >
          {asset.label}
        </button>
      ))}
    </div>
  );
}
