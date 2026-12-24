'use client';

import { useEffect, useState } from 'react';
import { useAppState } from '@/lib/store';
import { fetchTrades } from '@/lib/api';
import type { TradeKpis } from '@/lib/types';
import { formatPctValue, formatPnl } from '@/lib/format';

const ASSET_LABEL: Record<string, string> = {
  all: 'كل الأصول',
  gold: 'الذهب',
  eur: 'اليورو',
  btc: 'البيتكوين',
};

export default function HomeView() {
  const { activeAsset } = useAppState();
  const [kpis, setKpis] = useState<TradeKpis | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchTrades(activeAsset, '1M').then((res) => {
      if (!cancelled) setKpis(res.kpis);
    });
    return () => {
      cancelled = true;
    };
  }, [activeAsset]);

  const pnl = kpis?.netPnl ?? 0;

  return (
    <div>
      <div className="card">
        <div className="card-title">
          <span>ملخص {ASSET_LABEL[activeAsset]}</span>
          <span className="dim">الشهر</span>
        </div>
        <div className="dim" style={{ fontSize: 11, marginBottom: 4 }}>
          صافي الربح
        </div>
        <div className={`hero-stat ${pnl > 0 ? 'profit' : pnl < 0 ? 'loss' : ''}`}>
          {formatPnl(pnl)}
        </div>
        <div className="kpi-strip" style={{ marginTop: 16, marginBottom: 0 }}>
          <div className="kpi">
            <div className="kpi-label">نسبة الفوز</div>
            <div className="kpi-value">
              {formatPctValue(kpis?.winRate ?? 0)}
            </div>
          </div>
          <div className="kpi">
            <div className="kpi-label">الصفقات</div>
            <div className="kpi-value">{kpis?.tradeCount ?? 0}</div>
          </div>
        </div>
      </div>

      <div className="section-head">نشاط أخير</div>
      <div className="card">
        <div className="card-title">حالة البوت</div>
        <div className="trade-price-line">
          <span>الوضع</span>
          <span className="dim">اختبار افتراضي (TESTNET)</span>
        </div>
        <div className="trade-price-line">
          <span>الوسيط</span>
          <span className="dim">Binance Futures</span>
        </div>
        <div className="trade-price-line">
          <span>الأصول النشطة</span>
          <span className="dim">XAUUSDT</span>
        </div>
        <div className="notice" style={{ marginTop: 12 }}>
          هذا التطبيق عرضي للتشغيل والمتابعة. التداول حقيقي فقط على شبكة
          اختبار Binance، والتداول بالنقد معطّل.
        </div>
      </div>
    </div>
  );
}
