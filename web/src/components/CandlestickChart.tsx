'use client';

import { formatMarketPrice, movingAverage, type Candle, type ChartInterval, type Market } from '@/lib/market';

const W = 1000;
const PLOT_RIGHT = 906;
const TOP = 18;
const PRICE_BOTTOM = 260;
const VOLUME_BOTTOM = 318;

function intervalLabel(interval: ChartInterval, barsAgo: number, candle?: Candle): string {
  if (candle?.timestamp) {
    const iso = new Date(candle.timestamp).toISOString();
    return interval === '1d' ? iso.slice(5, 10) : `${iso.slice(5, 10)} ${iso.slice(11, 16)}`;
  }
  const minutes = barsAgo * ({ '1m': 1, '5m': 5, '15m': 15, '1h': 60, '4h': 240, '1d': 1440 }[interval]);
  if (!minutes) return 'LATEST';
  if (minutes >= 1440) return `−${Math.round(minutes / 1440)}d`;
  if (minutes >= 60) return `−${Math.round(minutes / 60)}h`;
  return `−${minutes}m`;
}

export default function CandlestickChart({
  candles, market, interval, indicators, annotations, source,
}: {
  candles: Candle[];
  market: Market;
  interval: ChartInterval;
  indicators: boolean;
  annotations: boolean;
  source: 'bot' | 'demo';
}) {
  const highest = Math.max(...candles.map((c) => c.high));
  const lowest = Math.min(...candles.map((c) => c.low));
  const range = highest - lowest || 1;
  const max = highest + range * 0.09;
  const min = lowest - range * 0.08;
  const y = (value: number) => TOP + ((max - value) / (max - min)) * (PRICE_BOTTOM - TOP);
  const step = (PLOT_RIGHT - 18) / candles.length;
  const x = (index: number) => 9 + index * step + step / 2;
  const price = candles[candles.length - 1].close;
  const maxVolume = Math.max(...candles.map((c) => c.volume)) || 1;
  const averages = [
    { period: 9, color: '#e3a75f' },
    { period: 21, color: '#aa8bd1' },
    { period: 50, color: '#59a99d' },
  ];
  const lineFor = (period: number) => movingAverage(candles, period).map((point, i) => point === null ? '' : `${i === period - 1 ? 'M' : 'L'}${x(i).toFixed(2)},${y(point).toFixed(2)}`).join(' ');
  const support = Math.min(...candles.slice(-20).map((c) => c.low));
  const resistance = Math.max(...candles.slice(-20).map((c) => c.high));

  return (
    <div className="chart-canvas" dir="ltr">
      <svg viewBox={`0 0 ${W} 344`} preserveAspectRatio="none" role="img" aria-label={source === 'bot' ? `شموع ${market.name} المغلقة من البوت` : `رسم شموع توضيحي لـ ${market.name}، ليس سعراً مباشراً`}>
        <defs>
          <linearGradient id="chartGlow" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor="#29c7ad" stopOpacity="0.045" /><stop offset="100%" stopColor="#29c7ad" stopOpacity="0" /></linearGradient>
        </defs>
        <rect x="0" y="0" width={PLOT_RIGHT} height={VOLUME_BOTTOM} fill="url(#chartGlow)" />
        {[0, 1, 2, 3, 4, 5].map((i) => {
          const lineY = TOP + i * ((PRICE_BOTTOM - TOP) / 5);
          const value = max - i * ((max - min) / 5);
          return <g key={`h${i}`}><line x1="0" x2={PLOT_RIGHT} y1={lineY} y2={lineY} className="chart-grid-line" /><text x="920" y={lineY + 4} className="chart-axis">{formatMarketPrice(value, market.decimals)}</text></g>;
        })}
        {[0, 1, 2, 3, 4].map((i) => {
          const lineX = 10 + i * ((PLOT_RIGHT - 20) / 4);
          const index = Math.round((candles.length - 1) * i / 4);
          return <g key={`v${i}`}><line x1={lineX} x2={lineX} y1="0" y2={VOLUME_BOTTOM} className="chart-grid-line vertical" /><text x={lineX} y="339" textAnchor={i === 0 ? 'start' : i === 4 ? 'end' : 'middle'} className="chart-axis">{intervalLabel(interval, candles.length - 1 - index, source === 'bot' ? candles[index] : undefined)}</text></g>;
        })}
        <line x1="0" x2={PLOT_RIGHT} y1={VOLUME_BOTTOM} y2={VOLUME_BOTTOM} className="chart-grid-line" />
        {candles.map((candle, i) => {
          const rising = candle.close >= candle.open;
          const color = rising ? '#4a9df2' : '#f06e73';
          const bodyTop = y(Math.max(candle.open, candle.close));
          const bodyHeight = Math.max(1.6, Math.abs(y(candle.open) - y(candle.close)));
          const volHeight = (candle.volume / maxVolume) * 42;
          return <g key={i}>
            <line x1={x(i)} x2={x(i)} y1={y(candle.high)} y2={y(candle.low)} stroke={color} strokeWidth="1.3" />
            <rect x={x(i) - step * 0.27} y={bodyTop} width={step * 0.54} height={bodyHeight} rx="0.6" fill={color} />
            <rect x={x(i) - step * 0.27} y={VOLUME_BOTTOM - volHeight} width={step * 0.54} height={volHeight} fill={color} opacity="0.28" />
          </g>;
        })}
        {indicators && averages.map((average) => <path key={average.period} d={lineFor(average.period)} fill="none" stroke={average.color} strokeWidth="1.6" vectorEffect="non-scaling-stroke" opacity="0.95" />)}
        {annotations && <g>
          <line x1="0" x2={PLOT_RIGHT} y1={y(support)} y2={y(support)} stroke="#3f91dd" strokeDasharray="6 5" opacity="0.8" />
          <line x1="0" x2={PLOT_RIGHT} y1={y(resistance)} y2={y(resistance)} stroke="#e3a75f" strokeDasharray="6 5" opacity="0.8" />
          <text x="20" y={y(support) - 7} fill="#70b7ff" className="chart-annotation">SUPPORT</text>
          <text x="20" y={y(resistance) - 7} fill="#e3a75f" className="chart-annotation">RESISTANCE</text>
        </g>}
        <line x1="0" x2={PLOT_RIGHT} y1={y(price)} y2={y(price)} stroke="#55aaf9" strokeWidth="1" strokeDasharray="3 4" opacity="0.8" />
        <rect x={PLOT_RIGHT} y={y(price) - 11} width="94" height="22" rx="4" fill="#388ee7" />
        <text x={PLOT_RIGHT + 47} y={y(price) + 4} textAnchor="middle" fill="#fff" className="chart-price-label">{formatMarketPrice(price, market.decimals)}</text>
      </svg>
      <span className="chart-watermark">HG <b>TRADING</b></span>
    </div>
  );
}
