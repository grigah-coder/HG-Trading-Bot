'use client';

import { TrendingUp } from 'lucide-react';
import { useAppState } from '@/lib/store';
import { formatMarketPrice, MARKETS, type MarketId } from '@/lib/market';

export function MarketIcon({ id, small = false }: { id: MarketId; small?: boolean }) {
  return <span className={`market-icon market-${id} ${small ? 'small' : ''}`} aria-hidden="true">{id === 'btc' ? <svg width="19" height="22" viewBox="0 0 20 24" fill="none"><path d="M8 2v20M12 2v20M5 5h7.2c2.6 0 4.2 1.3 4.2 3.4s-1.6 3.5-4.1 3.5H6m6.3 0c3 0 4.7 1.3 4.7 3.6s-1.8 3.6-4.7 3.6H5" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" /></svg> : id === 'eur' ? '€' : '✦'}</span>;
}

const SPARKS = [
  '0,23 8,21 15,24 22,18 29,20 36,14 43,16 50,11 57,13 64,6',
  '0,21 8,19 15,21 22,15 29,17 36,14 43,17 50,11 57,12 64,7',
  '0,24 8,22 15,25 22,18 29,20 36,16 43,18 50,11 57,12 64,4',
];

export default function AssetPicker() {
  const { activeAsset, setActiveAsset } = useAppState();
  return (
    <div className="market-strip" role="tablist" aria-label="اختيار الأصل">
      {MARKETS.map((market, index) => (
        <button key={market.id} type="button" role="tab" aria-selected={activeAsset === market.id}
          className={`market-tile ${activeAsset === market.id ? 'active' : ''}`}
          onClick={() => setActiveAsset(market.id)}>
          <div className="market-tile-head">
            <MarketIcon id={market.id} />
            <div className="market-tile-name"><strong>{market.name}</strong><span>{market.symbol}</span></div>
            <span className="market-change" dir="ltr">+{market.change.toFixed(2)}%</span>
          </div>
          <div className="market-tile-bottom">
            <strong dir="ltr">{formatMarketPrice(market.price, market.decimals)}</strong>
            <span className="market-mini-label">سعر توضيحي</span>
            <svg className="market-spark" viewBox="0 0 64 30" fill="none" aria-hidden="true"><polyline points={SPARKS[index]} stroke="currentColor" strokeWidth="1.6" vectorEffect="non-scaling-stroke" /></svg>
          </div>
          {activeAsset === market.id && <span className="market-selected"><TrendingUp size={12} /> المحدد</span>}
        </button>
      ))}
    </div>
  );
}
