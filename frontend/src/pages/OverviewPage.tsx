import React from 'react';
import {
  ArrowUpRight,
  ArrowDownRight,
  Check,
  AlertTriangle,
  Sparkles,
  ChevronRight,
  Layers,
} from 'lucide-react';
import { useFinance } from '../state/FinanceContext';
import {
  computeCashFlowForMonth,
  computeCategoryBehaviors,
  computeNetWorthForMonth,
  formatMoney,
  formatMonthLabel,
  transactionBaseAmount,
} from '../lib/analytics';
import type { ConfirmationItem } from '../types/finance';
import { NetWorthTrendChart } from '../components/Charts';

export const OverviewPage: React.FC = () => {
  const {
    accounts,
    balanceSnapshots,
    transactions,
    categories,
    members,
    config,
    fxRates,
    months,
    activeMonth,
    confirmations,
    confirmQueueItem,
    dismissQueueItem,
    setActiveTab,
    includeOneOffs,
  } = useFinance();

  const currentNW = computeNetWorthForMonth(
    activeMonth,
    accounts,
    balanceSnapshots,
    config.baseCurrency,
    fxRates,
  );
  const activeMonthIdx = months.indexOf(activeMonth);
  const hasPriorMonth = activeMonthIdx > 0;
  const prevMonthIdx = Math.max(0, activeMonthIdx - 1);
  const prevMonthShort = formatMonthLabel(months[prevMonthIdx]).split(' ')[0];
  const prevNW = computeNetWorthForMonth(
    months[prevMonthIdx],
    accounts,
    balanceSnapshots,
    config.baseCurrency,
    fxRates,
  );
  const nwDelta = currentNW.total - prevNW.total;
  const nwDeltaPct = prevNW.total !== 0 ? (nwDelta / Math.abs(prevNW.total)) * 100 : 0;
  const safeNwDeltaPct = Math.abs(nwDeltaPct) < 0.05 ? 0 : nwDeltaPct;

  const cashFlow = computeCashFlowForMonth(
    activeMonth,
    transactions,
    categories,
    config.baseCurrency,
    fxRates,
    { memberFilter: 'EVERYONE', includeOneOffs },
  );
  const countedOutflows =
    cashFlow.operatingOutflows + (includeOneOffs ? cashFlow.oneOffOutflows : 0);
  const headlineCashFlow = cashFlow.inflows - countedOutflows;

  const nwTrend = months.map((m) => ({
    monthKey: m,
    data: computeNetWorthForMonth(m, accounts, balanceSnapshots, config.baseCurrency, fxRates),
  }));

  const pendingItems = confirmations.filter((c) => c.status === 'pending');
  const behaviors = computeCategoryBehaviors(
    activeMonth,
    months,
    transactions,
    categories,
    members,
    config.baseCurrency,
    fxRates,
    { memberFilter: 'EVERYONE', includeOneOffs },
  );
  const elevatedBehaviors = behaviors.filter((b) => b.status === 'above');
  const aboveCount = elevatedBehaviors.length;

  const getConfirmationMonth = (item: ConfirmationItem): string | null => {
    if (item.categoryPeriod?.monthKey) return item.categoryPeriod.monthKey;
    const linkedTx = transactions.find((tx) => item.evidenceTransactionIds.includes(tx.id));
    return linkedTx?.monthKey ?? null;
  };

  const monthPendingItems = pendingItems.filter((item) => {
    const m = getConfirmationMonth(item);
    return m === null || m === activeMonth;
  });

  const getItemEvidenceTxns = (item: ConfirmationItem) =>
    transactions.filter((tx) => item.evidenceTransactionIds.includes(tx.id));

  const getItemBaseTotal = (item: ConfirmationItem) =>
    getItemEvidenceTxns(item).reduce(
      (sum, tx) => sum + Math.abs(transactionBaseAmount(tx, config.baseCurrency, fxRates)),
      0,
    );

  const formatList = (parts: string[]): string => {
    if (parts.length <= 1) return parts[0] ?? '';
    if (parts.length === 2) return `${parts[0]} and ${parts[1]}`;
    return `${parts.slice(0, -1).join(', ')}, and ${parts[parts.length - 1]}`;
  };

  const elevatedSummary = (() => {
    if (elevatedBehaviors.length === 0) return null;
    const shown = elevatedBehaviors
      .slice(0, 3)
      .map((b) => `${b.category.name} (+${Math.round(b.deltaPct)}%)`);
    const extra = elevatedBehaviors.length - shown.length;
    const listText =
      extra > 0
        ? `${shown.join(', ')}, and ${extra} more ${extra === 1 ? 'category' : 'categories'}`
        : formatList(shown);
    const verb = elevatedBehaviors.length === 1 ? 'is' : 'are';
    const bandNoun = elevatedBehaviors.length === 1 ? 'its typical band' : 'their typical bands';
    return `${listText} ${verb} running above ${bandNoun}`;
  })();

  const severityRank: Record<ConfirmationItem['severity'], number> = {
    alert: 0,
    attention: 1,
    info: 2,
  };

  const primaryPendingItem = (() => {
    if (monthPendingItems.length === 0) return null;
    const oneOff = monthPendingItems.find((item) => item.proposedMarkOneOff);
    if (oneOff) return oneOff;
    return [...monthPendingItems].sort(
      (a, b) => severityRank[a.severity] - severityRank[b.severity],
    )[0];
  })();

  const pendingWatchpointText = (() => {
    if (!primaryPendingItem) return null;
    const evTxns = getItemEvidenceTxns(primaryPendingItem);
    const totalBase = getItemBaseTotal(primaryPendingItem);
    const formattedTotal =
      evTxns.length > 0 ? formatMoney(totalBase, config.baseCurrency) : null;
    const merchants = Array.from(new Set(evTxns.map((tx) => tx.normalizedMerchant)));
    const merchantLabel = merchants.slice(0, 2).join(' & ');
    const catName =
      categories.find((c) => c.id === primaryPendingItem.proposedCategoryId)?.name ??
      'category';
    const remaining = monthPendingItems.length - 1;
    const othersSuffix =
      remaining > 0
        ? ` (plus ${remaining} more pending ${remaining === 1 ? 'item' : 'items'})`
        : '';

    if (primaryPendingItem.proposedMarkOneOff && formattedTotal && merchantLabel) {
      return `a ${formattedTotal} ${merchantLabel} charge is waiting for your one-off confirmation so it doesn’t skew ${catName} baselines${othersSuffix}`;
    }
    if (primaryPendingItem.severity === 'alert' && formattedTotal && merchantLabel) {
      return `flagged activity at ${merchantLabel} (${formattedTotal}) awaits review${othersSuffix}`;
    }
    if (formattedTotal && merchantLabel) {
      return `${formattedTotal} at ${merchantLabel} awaits confirmation${othersSuffix}`;
    }
    return `${monthPendingItems.length} ${monthPendingItems.length === 1 ? 'confirmation' : 'confirmations'} awaiting review`;
  })();

  const grossAssets =
    currentNW.liquidCash +
    currentNW.taxableInvestments +
    currentNW.retirement +
    currentNW.realAssets;
  const pct = (v: number) => (grossAssets > 0 && v > 0 ? Math.max(2, (v / grossAssets) * 100) : 0);

  return (
    <>
      {/* Top KPI Row */}
      <div className="grid-4">
        <div className="card">
          <div className="kpi-label">Household Net Worth</div>
          <div className="kpi-value num">{formatMoney(currentNW.total, config.baseCurrency)}</div>
          <div
            className={`kpi-delta num ${
              !hasPriorMonth || nwDelta === 0
                ? 'delta-muted'
                : nwDelta > 0
                  ? 'delta-pos'
                  : 'delta-neg'
            }`}
          >
            {hasPriorMonth ? (
              <>
                {nwDelta < 0 ? <ArrowDownRight size={14} /> : <ArrowUpRight size={14} />}
                {formatMoney(nwDelta, config.baseCurrency, { signed: true })} (
                {safeNwDeltaPct > 0 ? '+' : ''}
                {safeNwDeltaPct.toFixed(1)}%) vs {prevMonthShort}
              </>
            ) : (
              <>Earliest tracked period ({formatMonthLabel(activeMonth)})</>
            )}
          </div>
        </div>

        <div className="card">
          <div className="kpi-label">Liquid Cash & Invested</div>
          <div className="kpi-value-sm num" style={{ marginTop: 10 }}>
            {formatMoney(
              currentNW.liquidCash + currentNW.taxableInvestments + currentNW.retirement,
              config.baseCurrency,
            )}
          </div>
          <div className="kpi-delta delta-muted num">
            {formatMoney(currentNW.liquidCash, config.baseCurrency, { compact: true })} cash ·{' '}
            {formatMoney(
              currentNW.taxableInvestments + currentNW.retirement,
              config.baseCurrency,
              { compact: true },
            )}{' '}
            invested
          </div>
        </div>

        <div className="card">
          <div className="kpi-label">{formatMonthLabel(activeMonth)} Cash Flow</div>
          <div className="kpi-value-sm num" style={{ marginTop: 10 }}>
            {formatMoney(headlineCashFlow, config.baseCurrency, { signed: true })}
          </div>
          <div className={`kpi-delta num ${headlineCashFlow >= 0 ? 'delta-pos' : 'delta-neg'}`}>
            {cashFlow.savingsRatePct.toFixed(0)}% savings rate ·{' '}
            {formatMoney(cashFlow.inflows, config.baseCurrency, { compact: true })} in
            {includeOneOffs && cashFlow.oneOffOutflows > 0 ? ' · incl. one-offs' : ''}
          </div>
        </div>

        <div className="card">
          <div className="kpi-label">Needs Attention</div>
          <div className="kpi-value-sm num" style={{ marginTop: 10 }}>
            {pendingItems.length} {pendingItems.length === 1 ? 'item' : 'items'}
          </div>
          <div className="kpi-delta delta-muted">
            {aboveCount > 0
              ? `${aboveCount} category ${aboveCount === 1 ? 'band' : 'bands'} elevated`
              : 'All spending categories in typical band'}
          </div>
        </div>
      </div>

      {/* Main Split: Balance Sheet Breakdown & Trend + Needs Confirmation Queue */}
      <div className="grid-overview-main">
        <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
          {/* Asset Mix & Balance Sheet Card */}
          <div className="card">
            <div className="card-header">
              <div>
                <h2 className="card-title">Where Your Money Lives</h2>
                <p className="card-subtitle">
                  Gross assets {formatMoney(grossAssets, config.baseCurrency)} less{' '}
                  {formatMoney(Math.abs(currentNW.liabilities), config.baseCurrency)} liabilities
                  (reported in {config.baseCurrency})
                </p>
              </div>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setActiveTab('net-worth')}
              >
                Breakdown & Holdings <ChevronRight size={14} />
              </button>
            </div>

            <div className="stacked-bar" aria-label="Asset allocation breakdown">
              <div
                className="stacked-segment"
                style={{ width: `${pct(currentNW.liquidCash)}%`, background: 'var(--series-cash)' }}
                title="Liquid Cash"
              />
              <div
                className="stacked-segment"
                style={{
                  width: `${pct(currentNW.taxableInvestments)}%`,
                  background: 'var(--series-invested)',
                }}
                title="Taxable Brokerage"
              />
              <div
                className="stacked-segment"
                style={{
                  width: `${pct(currentNW.retirement)}%`,
                  background: 'var(--series-retirement)',
                }}
                title="Retirement"
              />
              <div
                className="stacked-segment"
                style={{ width: `${pct(currentNW.realAssets)}%`, background: 'var(--series-real)' }}
                title="Real / One-Off Assets"
              />
            </div>

            <div className="legend-row">
              <div className="legend-item num">
                <span className="legend-swatch" style={{ background: 'var(--series-cash)' }} />
                Cash {formatMoney(currentNW.liquidCash, config.baseCurrency, { compact: true })}
              </div>
              <div className="legend-item num">
                <span className="legend-swatch" style={{ background: 'var(--series-invested)' }} />
                Brokerage{' '}
                {formatMoney(currentNW.taxableInvestments, config.baseCurrency, { compact: true })}
              </div>
              <div className="legend-item num">
                <span
                  className="legend-swatch"
                  style={{ background: 'var(--series-retirement)' }}
                />
                Retirement{' '}
                {formatMoney(currentNW.retirement, config.baseCurrency, { compact: true })}
              </div>
              <div className="legend-item num">
                <span className="legend-swatch" style={{ background: 'var(--series-real)' }} />
                Real Assets{' '}
                {formatMoney(currentNW.realAssets, config.baseCurrency, { compact: true })}
              </div>
              <div className="legend-item num">
                <span className="legend-swatch" style={{ background: 'var(--series-debt)' }} />
                Liabilities{' '}
                {formatMoney(currentNW.liabilities, config.baseCurrency, { compact: true })}
              </div>
            </div>

            <div className="divider" style={{ margin: '18px 0 14px' }} />
            <NetWorthTrendChart points={nwTrend} currency={config.baseCurrency} />
          </div>

          {/* Calm AI Monthly Digest */}
          <div className="card">
            <div className="card-header" style={{ marginBottom: 10 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <Sparkles size={16} color="var(--accent-primary)" />
                <h2 className="card-title">{formatMonthLabel(activeMonth)} Summary</h2>
              </div>
              <span className="badge badge-neutral">
                Synthesized via {config.llm.stages.anomalyReview.model}
              </span>
            </div>
            <ul
              style={{
                margin: 0,
                paddingLeft: 18,
                display: 'flex',
                flexDirection: 'column',
                gap: 7,
                fontSize: 13.5,
                color: 'var(--ink-secondary)',
              }}
            >
              <li>
                {!hasPriorMonth ? (
                  <>
                    <strong style={{ color: 'var(--ink-primary)' }}>Net worth stands at </strong>
                    <span className="num">
                      {formatMoney(currentNW.total, config.baseCurrency)}
                    </span>{' '}
                    in {formatMonthLabel(activeMonth)} (earliest tracked period).
                  </>
                ) : nwDelta > 0 ? (
                  <>
                    <strong style={{ color: 'var(--ink-primary)' }}>Net worth rose </strong>
                    <span className="num">
                      {formatMoney(nwDelta, config.baseCurrency, { signed: true })}
                    </span>{' '}
                    vs {prevMonthShort} across investments, cash reserves
                    {currentNW.realAssets > 0 ? ', and property equity' : ''}.
                  </>
                ) : nwDelta < 0 ? (
                  <>
                    <strong style={{ color: 'var(--ink-primary)' }}>Net worth dipped </strong>
                    <span className="num">
                      {formatMoney(nwDelta, config.baseCurrency, { signed: true })}
                    </span>{' '}
                    vs {prevMonthShort} reflecting balance sheet and liability movements.
                  </>
                ) : (
                  <>
                    <strong style={{ color: 'var(--ink-primary)' }}>Net worth held steady</strong>{' '}
                    at{' '}
                    <span className="num">
                      {formatMoney(currentNW.total, config.baseCurrency)}
                    </span>{' '}
                    vs {prevMonthShort}.
                  </>
                )}
              </li>
              <li>
                <strong style={{ color: 'var(--ink-primary)' }}>
                  {includeOneOffs && cashFlow.oneOffOutflows > 0
                    ? 'Total cash flow (incl. one-offs)'
                    : 'Operating cash flow'}
                </strong>{' '}
                netted{' '}
                <span className="num">
                  {formatMoney(headlineCashFlow, config.baseCurrency, { signed: true })}
                </span>{' '}
                ({cashFlow.savingsRatePct.toFixed(0)}% savings rate){' '}
                {includeOneOffs && cashFlow.oneOffOutflows > 0 ? (
                  <>
                    including{' '}
                    <span className="num">
                      {formatMoney(cashFlow.oneOffOutflows, config.baseCurrency)}
                    </span>{' '}
                    in one-off events (internal transfers excluded).
                  </>
                ) : !includeOneOffs && cashFlow.oneOffOutflows > 0 ? (
                  <>
                    with internal credit card autopay and{' '}
                    <span className="num">
                      {formatMoney(cashFlow.oneOffOutflows, config.baseCurrency)}
                    </span>{' '}
                    in one-offs cleanly excluded.
                  </>
                ) : (
                  <>with internal credit card autopay cleanly excluded.</>
                )}
              </li>
              <li>
                {elevatedSummary && pendingWatchpointText ? (
                  <>
                    <strong style={{ color: 'var(--ink-primary)' }}>Key watchpoints:</strong>{' '}
                    {elevatedSummary}, and {pendingWatchpointText}.
                  </>
                ) : elevatedSummary ? (
                  <>
                    <strong style={{ color: 'var(--ink-primary)' }}>Key watchpoints:</strong>{' '}
                    {elevatedSummary};{' '}
                    {pendingItems.length === 0
                      ? 'no pending confirmations remain.'
                      : `no pending confirmations for ${formatMonthLabel(activeMonth)} (${pendingItems.length} open in another period).`}
                  </>
                ) : pendingWatchpointText ? (
                  <>
                    <strong style={{ color: 'var(--ink-primary)' }}>Key watchpoints:</strong> All
                    spending categories are within typical bands, while {pendingWatchpointText}.
                  </>
                ) : pendingItems.length === 0 ? (
                  <>
                    <strong style={{ color: 'var(--ink-primary)' }}>All clear:</strong> Every
                    spending category is within its typical band for {formatMonthLabel(activeMonth)}
                    , with no pending confirmations.
                  </>
                ) : (
                  <>
                    <strong style={{ color: 'var(--ink-primary)' }}>
                      All clear for {formatMonthLabel(activeMonth)}:
                    </strong>{' '}
                    Every spending category is within its typical band, with {pendingItems.length}{' '}
                    open review {pendingItems.length === 1 ? 'item' : 'items'} in another period.
                  </>
                )}
              </li>
            </ul>
          </div>
        </div>

        {/* Right Column: Needs Confirmation & Attention */}
        <div className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Confirmations & Anomalies</h2>
              <p className="card-subtitle">
                Short monthly review — confirm patterns once so Caspar learns silently.
              </p>
            </div>
            <button type="button" className="btn btn-sm" onClick={() => setActiveTab('queue')}>
              View All ({pendingItems.length})
            </button>
          </div>

          {pendingItems.length === 0 ? (
            <div
              style={{
                padding: '28px 16px',
                textAlign: 'center',
                background: 'var(--bg-canvas)',
                borderRadius: 'var(--radius-md)',
                color: 'var(--ink-secondary)',
              }}
            >
              <Layers size={22} style={{ color: 'var(--positive)', marginBottom: 8 }} />
              <div style={{ fontWeight: 600, color: 'var(--ink-primary)' }}>
                All caught up for {formatMonthLabel(activeMonth)}
              </div>
              <p style={{ fontSize: 12.5, color: 'var(--ink-muted)', marginTop: 4 }}>
                Drop in a new statement from the top bar to test the live ingestion and confirmation
                loop.
              </p>
            </div>
          ) : (
            <div className="queue-list">
              {pendingItems.slice(0, 4).map((item) => (
                <div
                  key={item.id}
                  style={{
                    padding: '13px 14px',
                    borderRadius: 'var(--radius-md)',
                    border: '1px solid var(--border-hairline)',
                    background: 'var(--bg-canvas)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 8,
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8 }}>
                    <span style={{ fontWeight: 600, fontSize: 13.5 }}>{item.title}</span>
                    {item.severity === 'alert' ? (
                      <span className="badge badge-danger">
                        <AlertTriangle size={11} /> Suspicious
                      </span>
                    ) : item.severity === 'attention' ? (
                      <span className="badge badge-warning">Deviation</span>
                    ) : (
                      <span className="badge badge-accent">Learn</span>
                    )}
                  </div>
                  <p style={{ fontSize: 12.5, color: 'var(--ink-secondary)', lineHeight: 1.45 }}>
                    {item.summaryPrompt}
                  </p>
                  <div className="queue-actions">
                    {item.proposedMarkOneOff ? (
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        onClick={() => confirmQueueItem(item.id, { markOneOff: true })}
                      >
                        <Check size={13} /> Mark One-Off
                      </button>
                    ) : item.proposedMerchantPattern ? (
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        onClick={() => confirmQueueItem(item.id)}
                      >
                        <Check size={13} /> Confirm & Learn
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => dismissQueueItem(item.id, 'Marked as expected.')}
                      >
                        <Check size={13} /> Looks Expected
                      </button>
                    )}
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      onClick={() => setActiveTab('queue')}
                    >
                      Inspect
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </>
  );
};
