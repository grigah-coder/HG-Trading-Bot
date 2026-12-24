'use client';

import { useAppState } from '@/lib/store';

/** A lightweight SVG price chart placeholder for the Chart tab. */
export default function ChartView() {
  const { activeAsset } = useAppState();

  const assetLabel =
    activeAsset === 'all'
      ? 'كل الأصول'
      : activeAsset === 'gold'
        ? 'الذهب'
        : activeAsset === 'eur'
          ? 'اليورو'
          : 'البيتكوين';

  // Static sample candlesticks for the placeholder.
  const points = [40, 55, 48, 62, 58, 70, 64, 78, 72, 88];
  const max = Math.max(...points);
  const min = Math.min(...points);
  const span = max - min || 1;
  const w = 320;
  const h = 120;
  const step = w / (points.length - 1);
  const coords = points.map((p, i) => [i * step, h - ((p - min) / span) * (h - 20) - 10]);
  const path = coords.map(([x, y], i) => `${i === 0 ? 'M' : 'L'}${x},${y}`).join(' ');

  return (
    <div>
      <div className="card">
        <div className="card-title">
          <span>مخطط {assetLabel}</span>
          <span className="dim">رجعي</span>
        </div>
        <svg className="spark" viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none">
          <defs>
            <linearGradient id="fill" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="var(--accent)" stopOpacity={0.35} />
              <stop offset="100%" stopColor="var(--accent)" stopOpacity={0} />
            </linearGradient>
          </defs>
          {[0.25, 0.5, 0.75].map((frac) => (
            <line
              key={frac}
              x1={0}
              x2={w}
              y1={h * frac}
              y2={h * frac}
              stroke="var(--border-soft)"
              strokeWidth={1}
            />
          ))}
          <path d={`${path} L${w},${h} L0,${h} Z`} fill="url(#fill)" />
          <path d={path} fill="none" stroke="var(--accent)" strokeWidth={2.5} />
        </svg>
        <div className="trade-price-line" style={{ marginTop: 10 }}>
          <span className="dim">البيانات مستندة إلى اختبار رجعي — غير موثّقة</span>
        </div>
      </div>
    </div>
  );
}
