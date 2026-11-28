import React, { useId, useState } from 'react';
import { Plus, Info } from 'lucide-react';
import { useFinance } from '../state/FinanceContext';
import {
  accountOwnershipMultiplier,
  computeAggregatedHoldings,
  computeNetWorthForMonth,
  convertAmount,
  formatMoney,
  formatMonthLabel,
} from '../lib/analytics';
import { MemberFilterBar } from '../components/MemberFilterBar';
import { NetWorthTrendChart } from '../components/Charts';

interface Props {
  onOpenLifeEvent: () => void;
}

export const NetWorthPage: React.FC<Props> = ({ onOpenLifeEvent }) => {
  const {
    accounts,
    balanceSnapshots,
    holdings,
    config,
    fxRates,
    months,
    activeMonth,
    memberFilter,
    setMemberFilter,
    members,
  } = useFinance();

  const [showNativeCurrency, setShowNativeCurrency] = useState(true);
  const nativeToggleId = useId();

  const nw = computeNetWorthForMonth(
    activeMonth,
    accounts,
    balanceSnapshots,
    config.baseCurrency,
    fxRates,
    memberFilter,
  );

  const nwTrend = months.map((m) => ({
    monthKey: m,
    data: computeNetWorthForMonth(
      m,
      accounts,
      balanceSnapshots,
      config.baseCurrency,
      fxRates,
      memberFilter,
    ),
  }));

  const { items: aggregatedHoldings, totalPortfolioBase } = computeAggregatedHoldings(
    holdings,
    accounts,
    config.baseCurrency,
    fxRates,
    memberFilter,
  );

  const latestHoldingMonth = holdings.reduce<string | null>((latest, h) => {
    const m = h.asOfDate.slice(0, 7);
    return !latest || m > latest ? m : latest;
  }, null);
  const isLatestHoldingMonth = latestHoldingMonth === null || activeMonth === latestHoldingMonth;
  const investedTotal = nw.taxableInvestments + nw.retirement;
  const rawHoldingsDelta = Math.abs(totalPortfolioBase - investedTotal);
  const holdingsReconciledDelta = rawHoldingsDelta < 0.005 ? 0 : rawHoldingsDelta;

  const visibleAccounts = accounts
    .map((acc) => {
      const mult = accountOwnershipMultiplier(acc, memberFilter);
      const latest = balanceSnapshots
        .filter((s) => s.accountId === acc.id && s.monthKey <= activeMonth)
        .sort((a, b) => b.monthKey.localeCompare(a.monthKey))[0];
      if (!latest || mult === 0) return null;
      const nativeBal = latest.balance * mult;
      const baseBal = convertAmount(nativeBal, latest.currency, config.baseCurrency, fxRates);
      return { acc, latest, nativeBal, baseBal, mult };
    })
    .filter(Boolean) as {
    acc: (typeof accounts)[number];
    latest: (typeof balanceSnapshots)[number];
    nativeBal: number;
    baseBal: number;
    mult: number;
  }[];

  const ownerLabel = (acc: (typeof accounts)[number]) => {
    if (acc.ownership.length > 1) return 'Joint (50/50)';
    const m = members.find((mem) => mem.id === acc.ownership[0]?.memberId);
    return m ? m.name : 'Joint';
  };

  return (
    <>
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: 12,
          flexWrap: 'wrap',
        }}
      >
        <MemberFilterBar value={memberFilter} onChange={setMemberFilter} />
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
          <label htmlFor={nativeToggleId} className="toggle-label">
            <button
              id={nativeToggleId}
              type="button"
              role="switch"
              aria-checked={showNativeCurrency}
              className={`toggle-track ${showNativeCurrency ? 'on' : ''}`}
              onClick={() => setShowNativeCurrency((v) => !v)}
            >
              <span className="toggle-thumb" aria-hidden="true" />
            </button>
            <span>Show native currency</span>
          </label>
          <button type="button" className="btn btn-sm" onClick={onOpenLifeEvent}>
            <Plus size={14} /> Add One-Off Asset / Event
          </button>
        </div>
      </div>

      {/* Summary KPIs */}
      <div className="grid-4">
        <div className="card">
          <div className="kpi-label">Net Worth ({formatMonthLabel(activeMonth)})</div>
          <div className="kpi-value-sm num" style={{ marginTop: 8 }}>
            {formatMoney(nw.total, config.baseCurrency)}
          </div>
          <div className="kpi-delta delta-muted">Reported in {config.baseCurrency}</div>
        </div>
        <div className="card">
          <div className="kpi-label">Liquid Cash</div>
          <div className="kpi-value-sm num" style={{ marginTop: 8 }}>
            {formatMoney(nw.liquidCash, config.baseCurrency)}
          </div>
          <div className="kpi-delta delta-muted">Checking, HYS & EUR reserve</div>
        </div>
        <div className="card">
          <div className="kpi-label">Invested Portfolio</div>
          <div className="kpi-value-sm num" style={{ marginTop: 8 }}>
            {formatMoney(nw.taxableInvestments + nw.retirement, config.baseCurrency)}
          </div>
          <div className="kpi-delta delta-muted num">
            {aggregatedHoldings.length} symbols across brokerages
          </div>
        </div>
        <div className="card">
          <div className="kpi-label">Real Equity & Debt</div>
          <div className="kpi-value-sm num" style={{ marginTop: 8 }}>
            {formatMoney(nw.realAssets + nw.liabilities, config.baseCurrency)}
          </div>
          <div className="kpi-delta delta-muted num">
            {formatMoney(nw.realAssets, config.baseCurrency, { compact: true })} real ·{' '}
            {formatMoney(nw.liabilities, config.baseCurrency, { compact: true })} debt
          </div>
        </div>
      </div>

      {/* Trend Chart */}
      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">Net Worth Trajectory</h2>
            <p className="card-subtitle">
              Notice how the June 2026 home purchase converted liquid cash into home equity smoothly
              without an artificial net-worth cliff.
            </p>
          </div>
        </div>
        <NetWorthTrendChart points={nwTrend} currency={config.baseCurrency} />
      </div>

      {/* Cross-Brokerage Individual Equity & ETF Holdings */}
      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">Individual Equity & ETF Holdings (Cross-Brokerage Rollup)</h2>
            <p className="card-subtitle">
              {aggregatedHoldings.length === 0
                ? 'No brokerage holdings held under the current household member selection.'
                : !isLatestHoldingMonth && latestHoldingMonth !== null
                  ? `Showing latest statement positions as of ${formatMonthLabel(latestHoldingMonth)} — total portfolio ${formatMoney(totalPortfolioBase, config.baseCurrency)} (${formatMonthLabel(activeMonth)} invested balance is ${formatMoney(investedTotal, config.baseCurrency)}).`
                  : `Extracted from periodic brokerage statements and aggregated by symbol — total portfolio ${formatMoney(totalPortfolioBase, config.baseCurrency)}.`}
            </p>
          </div>
          {aggregatedHoldings.length === 0 ? (
            <span className="badge badge-neutral">No Holdings for Selection</span>
          ) : !isLatestHoldingMonth && latestHoldingMonth !== null ? (
            <span className="badge badge-neutral">
              Latest Statement Holdings (as of {formatMonthLabel(latestHoldingMonth)})
            </span>
          ) : (
            <span
              className={`badge ${holdingsReconciledDelta === 0 ? 'badge-positive' : 'badge-warning'}`}
            >
              Holdings Reconciled ·{' '}
              {formatMoney(holdingsReconciledDelta, config.baseCurrency, { decimals: 2 })} Delta
            </span>
          )}
        </div>

        {aggregatedHoldings.length === 0 ? (
          <div
            style={{
              padding: '20px 16px',
              textAlign: 'center',
              background: 'var(--bg-canvas)',
              borderRadius: 'var(--radius-md)',
              border: '1px solid var(--border-hairline)',
              color: 'var(--ink-muted)',
              fontSize: 13,
            }}
          >
            No equity or ETF positions attributed to this selection.
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>Security</th>
                  <th>Class</th>
                  <th>Accounts</th>
                  <th className="text-right">Shares / Units</th>
                  <th className="text-right">Weight</th>
                  <th className="text-right">Value ({config.baseCurrency})</th>
                </tr>
              </thead>
              <tbody>
                {aggregatedHoldings.map((h) => (
                  <tr key={h.symbol}>
                    <td className="mono" style={{ fontWeight: 600 }}>
                      {h.symbol}
                    </td>
                    <td>{h.name}</td>
                    <td>
                      <span className="badge badge-neutral" style={{ textTransform: 'uppercase' }}>
                        {h.assetClass}
                      </span>
                    </td>
                    <td style={{ fontSize: 12, color: 'var(--ink-secondary)' }}>
                      {h.accounts.map((a) => a.accountName).join(', ')}
                    </td>
                    <td className="text-right mono">
                      {h.totalQuantity.toLocaleString('en-US', { maximumFractionDigits: 1 })}
                    </td>
                    <td className="text-right num">{h.weightPct.toFixed(1)}%</td>
                    <td className="text-right num" style={{ fontWeight: 600 }}>
                      {formatMoney(h.totalValueBase, config.baseCurrency)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* All Accounts & Balance Sheet */}
      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">Accounts & Balance Sheet</h2>
            <p className="card-subtitle">
              All balances stored in native currency and converted via cached FX rates.
            </p>
          </div>
        </div>

        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Account</th>
                <th>Institution</th>
                <th>Ownership</th>
                <th>Source / Valuation</th>
                {showNativeCurrency && <th className="text-right">Native Balance</th>}
                <th className="text-right">Value ({config.baseCurrency})</th>
              </tr>
            </thead>
            <tbody>
              {visibleAccounts.map(({ acc, latest, nativeBal, baseBal }) => (
                <tr key={acc.id}>
                  <td>
                    <div style={{ fontWeight: 600 }}>{acc.name}</div>
                    {acc.subtype && (
                      <div style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>{acc.subtype}</div>
                    )}
                  </td>
                  <td>{acc.institution}</td>
                  <td>
                    <span className="badge badge-neutral">{ownerLabel(acc)}</span>
                  </td>
                  <td>
                    {acc.type === 'real_asset' ? (
                      <span className="badge badge-warning">
                        <Info size={11} /> One-Off · {acc.lastValuationNote ?? latest.asOfDate}
                      </span>
                    ) : (
                      <span style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                        Statement ({latest.asOfDate})
                      </span>
                    )}
                  </td>
                  {showNativeCurrency && (
                    <td className="text-right mono" style={{ color: 'var(--ink-secondary)' }}>
                      {formatMoney(nativeBal, acc.currency)} {acc.currency}
                    </td>
                  )}
                  <td
                    className="text-right num"
                    style={{
                      fontWeight: 600,
                      color: baseBal < 0 ? 'var(--danger)' : 'var(--ink-primary)',
                    }}
                  >
                    {formatMoney(baseBal, config.baseCurrency)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </>
  );
};
