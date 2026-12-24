'use client';

import { useEffect, useState } from 'react';
import { CircleHelp, ShieldCheck } from 'lucide-react';
import { fetchBotPositions, type BrokerPosition } from '@/lib/api';
import { formatMarketPrice, marketFor } from '@/lib/market';
import { useAppState } from '@/lib/store';
import { MarketIcon } from './AssetPicker';

/** Actual testnet positions are kept separate from the local practice sandbox. */
export default function BotPositions() {
  const { botState } = useAppState();
  const [positions, setPositions] = useState<BrokerPosition[] | null>(null);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    if (!botState) return;
    let cancelled = false;
    let retry: ReturnType<typeof setTimeout> | undefined;
    setLoading(true);
    setPositions(null);
    const load = async (allowRetry: boolean) => {
      const result = await fetchBotPositions(botState);
      if (cancelled) return;
      if (result === null && allowRetry && botState.openPositions > 0) {
        // State is published just before positions, so allow the rows to catch up.
        retry = setTimeout(() => { void load(false); }, 2000);
        return;
      }
      setPositions(result);
      setLoading(false);
    };
    void load(true);
    return () => { cancelled = true; if (retry) clearTimeout(retry); };
  }, [botState]);
  if (!botState) return null;
  return <section className="panel positions-panel broker-positions">
    <div className="panel-header positions-header"><div><div className="panel-title-row"><h2>مراكز البوت على Testnet</h2><span className="count-chip">{positions?.length ?? '—'}</span></div><p>عرض للقراءة فقط من آخر حالة منشورة</p></div><span className="example-badge"><ShieldCheck size={12} /> TESTNET</span></div>
    {loading ? <div className="empty-state compact-empty">جارٍ التحقق من المراكز…</div> : positions === null ? <div className="empty-state compact-empty">تعذّر تأكيد المراكز أو أن البيانات قديمة. راجع الوسيط التجريبي.</div> : positions.length === 0 ? <div className="empty-state compact-empty">لا توجد مراكز مفتوحة في آخر حالة متاحة.</div> : <div className="position-list">
      <div className="position-table-head"><span>الأصل</span><span>الكمية</span><span>سعر الدخول</span><span>ربح / خسارة غير محققة</span><span /></div>
      {positions.map((position) => {
        const market = position.asset ? marketFor(position.asset) : null;
        return <div className="position-row" key={position.symbol}><div className="position-asset">{position.asset ? <MarketIcon id={position.asset} small /> : <span className="market-icon small market-gold">•</span>}<span><strong>{market?.name ?? position.symbol}</strong><small>{position.side === 'long' ? 'شراء' : 'بيع'} · Testnet</small></span></div><span className="position-number" dir="ltr">{position.quantity.toLocaleString('en-US', { maximumFractionDigits: 6 })} <small>{market?.unit ?? ''}</small></span><span className="position-number entry-price" dir="ltr">{formatMarketPrice(position.entryPrice, market?.decimals ?? 2)}</span><span className={`position-pnl ${position.unrealizedPnl >= 0 ? 'profit' : 'loss'}`} dir="ltr">{position.unrealizedPnl >= 0 ? '+' : '−'}${formatMarketPrice(Math.abs(position.unrealizedPnl), 2)}</span><span /></div>;
      })}
    </div>}
    <div className="positions-note"><CircleHelp size={14} /> المراكز المنشورة للمتابعة فقط. إدارة أو إغلاق مركز الوسيط غير متاح من الواجهة.</div>
  </section>;
}
