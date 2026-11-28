import React, { useId, useState } from 'react';
import { AlertTriangle, CheckCircle2, ArrowDownRight } from 'lucide-react';
import { useFinance } from '../state/FinanceContext';
import {
  type CategoryBehaviorItem,
  computeCashFlowForMonth,
  computeCategoryBehaviors,
  formatMoney,
  formatMonthLabel,
} from '../lib/analytics';
import { MemberFilterBar } from '../components/MemberFilterBar';
import { CashFlowBarChart } from '../components/Charts';
import { CategoryEvidenceDrawer } from '../components/CategoryEvidenceDrawer';

export const CashFlowPage: React.FC = () => {
  const {
    transactions,
    categories,
    members,
    config,
    fxRates,
    months,
    activeMonth,
    setActiveMonth,
    memberFilter,
    setMemberFilter,
    includeOneOffs,
    setIncludeOneOffs,
  } = useFinance();

  const [selectedCategoryId, setSelectedCategoryId] = useState<string | null>(null);
  const oneOffToggleId = useId();

  const monthlySeries = months.map((m) =>
    computeCashFlowForMonth(m, transactions, categories, config.baseCurrency, fxRates, {
      memberFilter,
      includeOneOffs,
    }),
  );

  const activeCF =
    monthlySeries.find((s) => s.monthKey === activeMonth) ??
    monthlySeries[monthlySeries.length - 1];

  const behaviors = computeCategoryBehaviors(
    activeMonth,
    months,
    transactions,
    categories,
    members,
    config.baseCurrency,
    fxRates,
    { memberFilter, includeOneOffs },
  );

  const selectedBehavior: CategoryBehaviorItem | null =
    behaviors.find((b) => b.category.id === selectedCategoryId) ?? null;

  if (selectedCategoryId !== null && !selectedBehavior) {
    setSelectedCategoryId(null);
  }

  return (
    <>
      {/* Controls Row */}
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

        <div style={{ display: 'flex', alignItems: 'center', gap: 14, flexWrap: 'wrap' }}>
          <label htmlFor={oneOffToggleId} className="toggle-label">
            <button
              id={oneOffToggleId}
              type="button"
              role="switch"
              aria-checked={includeOneOffs}
              className={`toggle-track ${includeOneOffs ? 'on' : ''}`}
              onClick={() => setIncludeOneOffs(!includeOneOffs)}
            >
              <span className="toggle-thumb" aria-hidden="true" />
            </button>
            <span>Include One-Off Events (e.g. Home Down Payment)</span>
          </label>
        </div>
      </div>

      {/* Cash Flow Summary KPIs */}
      <div className="grid-4">
        <div className="card">
          <div className="kpi-label">Inflows ({formatMonthLabel(activeMonth)})</div>
          <div className="kpi-value-sm num delta-pos" style={{ marginTop: 8 }}>
            {formatMoney(activeCF.inflows, config.baseCurrency)}
          </div>
          <div className="kpi-delta delta-muted">Paychecks, dividends & FX credits</div>
        </div>
        <div className="card">
          <div className="kpi-label">Operating Spending</div>
          <div className="kpi-value-sm num" style={{ marginTop: 8 }}>
            {formatMoney(
              activeCF.operatingOutflows + (includeOneOffs ? activeCF.oneOffOutflows : 0),
              config.baseCurrency,
            )}
          </div>
          <div className="kpi-delta delta-muted">
            {activeCF.oneOffOutflows > 0 && !includeOneOffs
              ? `Excludes ${formatMoney(activeCF.oneOffOutflows, config.baseCurrency)} one-off`
              : 'Internal transfers excluded'}
          </div>
        </div>
        <div className="card">
          <div className="kpi-label">Savings & Investments</div>
          <div className="kpi-value-sm num" style={{ marginTop: 8 }}>
            {formatMoney(activeCF.savingsInvestments, config.baseCurrency)}
          </div>
          <div className="kpi-delta delta-muted">Auto-invested to brokerage</div>
        </div>
        <div className="card">
          <div className="kpi-label">Effective Savings Rate</div>
          <div className="kpi-value-sm num" style={{ marginTop: 8 }}>
            {activeCF.savingsRatePct.toFixed(1)}%
          </div>
          <div className="kpi-delta delta-muted num">
            Unallocated cash {formatMoney(activeCF.netCashFlow, config.baseCurrency, { signed: true })}
          </div>
        </div>
      </div>

      {/* Monthly Cash Flow Bar Chart */}
      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">Monthly Cash Flow</h2>
            <p className="card-subtitle">
              Internal credit card payments and account transfers are automatically paired and
              excluded. Try clicking <strong>Jun</strong> and toggling “Include One-Off Events” to
              see how the $130k down payment is isolated.
            </p>
          </div>
          <select
            className="select"
            value={activeMonth}
            onChange={(e) => setActiveMonth(e.target.value)}
            aria-label="Select month"
          >
            {months.map((m) => (
              <option key={m} value={m}>
                {formatMonthLabel(m)}
              </option>
            ))}
          </select>
        </div>
        <CashFlowBarChart
          series={monthlySeries}
          currency={config.baseCurrency}
          includeOneOffs={includeOneOffs}
          activeMonth={activeMonth}
          onSelectMonth={setActiveMonth}
        />
      </div>

      {/* Aggregate Category Behavior Cards */}
      <div>
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'baseline',
            marginBottom: 12,
            flexWrap: 'wrap',
            gap: 8,
          }}
        >
          <div>
            <h2 style={{ fontSize: 17 }}>
              Category Behavior — {formatMonthLabel(activeMonth)}
            </h2>
            <p style={{ fontSize: 12.5, color: 'var(--ink-muted)', marginTop: 2 }}>
              Focused on aggregate bands (rolling median ± MAD) instead of per-transaction tagging.
              Click any card to inspect underlying evidence or override a rule.
            </p>
          </div>
          <span className="badge badge-neutral">
            {behaviors.length} active spending categories
          </span>
        </div>

        <div className="category-grid">
          {behaviors.map((b) => {
            const scaleMax = Math.max(b.bandHigh * 1.4, b.currentAmount * 1.15, 1);
            const lowPct = Math.min(100, (b.bandLow / scaleMax) * 100);
            const highPct = Math.min(100, (b.bandHigh / scaleMax) * 100);
            const currPct = Math.min(98, Math.max(2, (b.currentAmount / scaleMax) * 100));

            return (
              <button
                key={b.category.id}
                type="button"
                className="behavior-card"
                onClick={() => setSelectedCategoryId(b.category.id)}
              >
                <div className="behavior-top">
                  <div>
                    <div className="behavior-name">{b.category.name}</div>
                    <div className="behavior-amount num" style={{ marginTop: 4 }}>
                      {formatMoney(b.currentAmount, config.baseCurrency)}
                    </div>
                  </div>
                  {b.status === 'above' ? (
                    <span className="badge badge-warning">
                      <AlertTriangle size={11} /> +{Math.round(b.deltaPct)}% above band
                    </span>
                  ) : b.status === 'below' ? (
                    <span className="badge badge-positive">
                      <ArrowDownRight size={12} /> Below typical
                    </span>
                  ) : b.status === 'new' ? (
                    <span className="badge badge-neutral">New / Variable</span>
                  ) : (
                    <span className="badge badge-positive">
                      <CheckCircle2 size={11} /> In typical band
                    </span>
                  )}
                </div>

                <div>
                  <div className="band-track">
                    {b.medianAmount > 0 && (
                      <div
                        className="band-range"
                        style={{
                          left: `${lowPct}%`,
                          width: `${Math.max(6, highPct - lowPct)}%`,
                        }}
                      />
                    )}
                    <div
                      className={`band-marker ${b.status === 'above' ? 'above' : b.status === 'below' ? 'below' : ''}`}
                      style={{ left: `${currPct}%` }}
                    />
                  </div>
                  <div className="behavior-meta" style={{ marginTop: 7 }}>
                    <span className="num">
                      {b.medianAmount > 0
                        ? `Typical ${formatMoney(b.bandLow, config.baseCurrency)}–${formatMoney(b.bandHigh, config.baseCurrency)}`
                        : 'No prior baseline yet'}
                    </span>
                    <span>
                      {b.transactionCount} {b.transactionCount === 1 ? 'item' : 'items'}
                    </span>
                  </div>
                </div>

                {b.memberSplit.length > 0 && (
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    {b.memberSplit.slice(0, 3).map((s) => (
                      <span
                        key={s.label}
                        style={{
                          fontSize: 11.5,
                          color: 'var(--ink-secondary)',
                          display: 'inline-flex',
                          alignItems: 'center',
                          gap: 5,
                          background: 'var(--bg-canvas)',
                          padding: '2px 7px',
                          borderRadius: 'var(--radius-pill)',
                        }}
                        className="num"
                      >
                        <span className="member-dot" style={{ background: s.color }} />
                        {s.label} {formatMoney(s.amount, config.baseCurrency)}
                      </span>
                    ))}
                  </div>
                )}

                {b.excludedOneOffTotal > 0 && (
                  <div style={{ fontSize: 11.5, color: 'var(--warning)' }}>
                    Excludes {formatMoney(b.excludedOneOffTotal, config.baseCurrency)} one-off
                    exception
                  </div>
                )}
              </button>
            );
          })}
        </div>
      </div>

      <CategoryEvidenceDrawer
        item={selectedBehavior}
        onClose={() => setSelectedCategoryId(null)}
      />
    </>
  );
};
