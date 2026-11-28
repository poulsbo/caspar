import React, { useState } from 'react';
import type { CurrencyCode } from '../types/finance';
import {
  formatMoney,
  formatMonthLabel,
  type MonthlyCashFlow,
  type NetWorthBreakdown,
} from '../lib/analytics';

interface NetWorthPoint {
  monthKey: string;
  data: NetWorthBreakdown;
}

export const NetWorthTrendChart: React.FC<{
  points: NetWorthPoint[];
  currency: CurrencyCode;
}> = ({ points, currency }) => {
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);
  if (points.length === 0) return null;

  const width = 680;
  const height = 228;
  const pad = { top: 20, right: 20, bottom: 30, left: 62 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  const safeNum = (v: number): number => (Number.isFinite(v) ? v : 0);
  const totals = points.map((p) => safeNum(p.data.total));
  const rawMin = Math.min(...totals);
  const rawMax = Math.max(...totals);
  const minVal = rawMin < 0 ? rawMin * 1.08 : rawMin * 0.92;
  const maxVal = rawMax < 0 ? rawMax * 0.95 : rawMax * 1.05;
  const rawSpan = maxVal - minVal;
  const span = Number.isFinite(rawSpan) && rawSpan > 0 ? rawSpan : 300;

  const xAt = (i: number) =>
    pad.left + (points.length === 1 ? plotW / 2 : (i / (points.length - 1)) * plotW);
  const yAt = (v: number) => {
    const safeV = safeNum(v);
    const y = pad.top + plotH - ((safeV - minVal) / span) * plotH;
    return Number.isFinite(y) ? y : pad.top + plotH;
  };

  const linePath = points
    .map((p, i) => `${i === 0 ? 'M' : 'L'} ${xAt(i).toFixed(1)} ${yAt(p.data.total).toFixed(1)}`)
    .join(' ');
  const areaPath = `${linePath} L ${xAt(points.length - 1).toFixed(1)} ${(pad.top + plotH).toFixed(1)} L ${xAt(0).toFixed(1)} ${(pad.top + plotH).toFixed(1)} Z`;

  const yTicks = [0, 1 / 3, 2 / 3, 1].map((t) => minVal + t * span);
  const activeIdx = hoveredIdx ?? points.length - 1;
  const activePoint = points[activeIdx];

  return (
    <div>
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'baseline',
          marginBottom: 8,
          flexWrap: 'wrap',
          gap: 8,
        }}
      >
        <div style={{ fontSize: 12.5, color: 'var(--ink-secondary)' }}>
          <strong>{formatMonthLabel(activePoint.monthKey)}</strong>:{' '}
          <span className="num" style={{ color: 'var(--ink-primary)', fontWeight: 600 }}>
            {formatMoney(activePoint.data.total, currency)}
          </span>
        </div>
        <div style={{ display: 'flex', gap: 14, fontSize: 12, color: 'var(--ink-muted)' }}>
          <span className="num">
            Cash {formatMoney(activePoint.data.liquidCash, currency, { compact: true })}
          </span>
          <span className="num">
            Invested{' '}
            {formatMoney(
              activePoint.data.taxableInvestments + activePoint.data.retirement,
              currency,
              { compact: true },
            )}
          </span>
          <span className="num">
            Real Equity{' '}
            {formatMoney(
              activePoint.data.realAssets + activePoint.data.liabilities,
              currency,
              { compact: true },
            )}
          </span>
        </div>
      </div>

      <svg
        viewBox={`0 0 ${width} ${height}`}
        style={{ width: '100%', height: 'auto', display: 'block' }}
        role="img"
        aria-label="Net worth trend over time"
      >
        <defs>
          <linearGradient id="nwAreaGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#1f3b4d" stopOpacity="0.16" />
            <stop offset="100%" stopColor="#1f3b4d" stopOpacity="0.01" />
          </linearGradient>
        </defs>

        {yTicks.map((tick, idx) => {
          const y = yAt(tick);
          return (
            <g key={idx}>
              <line
                x1={pad.left}
                x2={width - pad.right}
                y1={y}
                y2={y}
                stroke="#e5e2d9"
                strokeDasharray="3 3"
              />
              <text
                x={pad.left - 10}
                y={y + 4}
                textAnchor="end"
                fontSize="11"
                fill="#7c817d"
                className="num"
              >
                {formatMoney(tick, currency, { compact: true })}
              </text>
            </g>
          );
        })}

        <path d={areaPath} fill="url(#nwAreaGrad)" />
        <path d={linePath} fill="none" stroke="#1f3b4d" strokeWidth="2.4" strokeLinecap="round" />

        {points.map((p, i) => {
          const cx = xAt(i);
          const cy = yAt(p.data.total);
          const isActive = i === activeIdx;
          return (
            <g
              key={p.monthKey}
              style={{ cursor: 'pointer' }}
              onMouseEnter={() => setHoveredIdx(i)}
              onMouseLeave={() => setHoveredIdx(null)}
            >
              {isActive && (
                <line
                  x1={cx}
                  x2={cx}
                  y1={pad.top}
                  y2={pad.top + plotH}
                  stroke="#d3cec2"
                  strokeDasharray="2 2"
                />
              )}
              <circle
                cx={cx}
                cy={cy}
                r={isActive ? 5 : 3.2}
                fill={isActive ? '#1f3b4d' : '#ffffff'}
                stroke="#1f3b4d"
                strokeWidth="2"
              />
              <rect
                x={cx - 24}
                y={pad.top}
                width={48}
                height={plotH + 24}
                fill="transparent"
              />
              <text
                x={cx}
                y={height - 8}
                textAnchor="middle"
                fontSize="11"
                fill={isActive ? '#171918' : '#7c817d'}
                fontWeight={isActive ? 600 : 400}
              >
                {formatMonthLabel(p.monthKey).split(' ')[0]}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
};

export const CashFlowBarChart: React.FC<{
  series: MonthlyCashFlow[];
  currency: CurrencyCode;
  includeOneOffs: boolean;
  activeMonth: string;
  onSelectMonth: (monthKey: string) => void;
}> = ({ series, currency, includeOneOffs, activeMonth, onSelectMonth }) => {
  if (series.length === 0) return null;

  const width = 680;
  const height = 224;
  const pad = { top: 18, right: 16, bottom: 32, left: 60 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  const safeNonNeg = (v: number): number => (Number.isFinite(v) && v > 0 ? v : 0);
  const rawMaxVal = Math.max(
    0,
    ...series.map((s) =>
      Math.max(
        safeNonNeg(s.inflows),
        safeNonNeg(s.operatingOutflows) +
          (includeOneOffs ? safeNonNeg(s.oneOffOutflows) : 0) +
          safeNonNeg(s.savingsInvestments),
      ),
    ),
  );
  const maxVal = Number.isFinite(rawMaxVal) && rawMaxVal > 0 ? rawMaxVal : 100;
  const yScale = (v: number) => {
    const scaled = (safeNonNeg(v) / (maxVal * 1.1)) * plotH;
    return Number.isFinite(scaled) ? Math.min(plotH, Math.max(0, scaled)) : 0;
  };
  const groupW = plotW / series.length;
  const barW = Math.min(20, groupW * 0.28);

  const ticks = [0, 0.5, 1].map((t) => maxVal * 1.1 * t);

  return (
    <div>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        style={{ width: '100%', height: 'auto', display: 'block' }}
        role="img"
        aria-label="Monthly cash flow inflows versus outflows"
      >
        {ticks.map((tick, idx) => {
          const y = pad.top + plotH - yScale(tick);
          return (
            <g key={idx}>
              <line
                x1={pad.left}
                x2={width - pad.right}
                y1={y}
                y2={y}
                stroke="#e5e2d9"
                strokeDasharray="3 3"
              />
              <text
                x={pad.left - 8}
                y={y + 4}
                textAnchor="end"
                fontSize="11"
                fill="#7c817d"
                className="num"
              >
                {formatMoney(tick, currency, { compact: true })}
              </text>
            </g>
          );
        })}

        {series.map((s, i) => {
          const centerX = pad.left + i * groupW + groupW / 2;
          const isSelected = s.monthKey === activeMonth;

          const inH = yScale(s.inflows);
          const outTotal =
            s.operatingOutflows + (includeOneOffs ? s.oneOffOutflows : 0);
          const outH = yScale(outTotal);
          const savH = yScale(s.savingsInvestments);
          const baseY = pad.top + plotH;

          return (
            <g
              key={s.monthKey}
              style={{ cursor: 'pointer' }}
              onClick={() => onSelectMonth(s.monthKey)}
            >
              {isSelected && (
                <rect
                  x={centerX - groupW * 0.42}
                  y={pad.top - 4}
                  width={groupW * 0.84}
                  height={plotH + 8}
                  rx="6"
                  fill="#efede7"
                />
              )}
              {/* Inflows bar */}
              <rect
                x={centerX - barW - 2}
                y={baseY - inH}
                width={barW}
                height={Math.max(1, inH)}
                rx="3"
                fill="#1b6b4f"
                opacity={isSelected ? 1 : 0.78}
              />
              {/* Outflows + Savings stacked bar */}
              <rect
                x={centerX + 2}
                y={baseY - outH}
                width={barW}
                height={Math.max(1, outH)}
                rx="3"
                fill={includeOneOffs && s.oneOffOutflows > 0 ? '#a85614' : '#274c6b'}
                opacity={isSelected ? 1 : 0.8}
              />
              {savH > 1 && (
                <rect
                  x={centerX + 2}
                  y={baseY - outH - savH - 1}
                  width={barW}
                  height={savH}
                  rx="2"
                  fill="#7ca1b8"
                  opacity={isSelected ? 1 : 0.75}
                />
              )}
              <text
                x={centerX}
                y={height - 10}
                textAnchor="middle"
                fontSize="11"
                fill={isSelected ? '#171918' : '#7c817d'}
                fontWeight={isSelected ? 600 : 400}
              >
                {formatMonthLabel(s.monthKey).split(' ')[0]}
              </text>
            </g>
          );
        })}
      </svg>
      <div className="legend-row" style={{ marginTop: 6 }}>
        <div className="legend-item">
          <span className="legend-swatch" style={{ background: '#1b6b4f' }} />
          Inflows
        </div>
        <div className="legend-item">
          <span className="legend-swatch" style={{ background: '#274c6b' }} />
          Operating Spending
        </div>
        <div className="legend-item">
          <span className="legend-swatch" style={{ background: '#7ca1b8' }} />
          Savings & Investments
        </div>
        {includeOneOffs && (
          <div className="legend-item">
            <span className="legend-swatch" style={{ background: '#a85614' }} />
            Includes One-Off Events
          </div>
        )}
        <span style={{ marginLeft: 'auto', fontSize: 11.5, color: 'var(--ink-muted)' }}>
          Click any month to inspect
        </span>
      </div>
    </div>
  );
};
