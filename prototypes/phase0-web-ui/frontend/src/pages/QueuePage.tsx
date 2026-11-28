import React, { useState } from 'react';
import {
  Check,
  AlertTriangle,
  SlidersHorizontal,
  Sparkles,
  Flag,
  CheckCircle2,
} from 'lucide-react';
import { useFinance } from '../state/FinanceContext';
import {
  compatibleCategoriesForTransaction,
  formatMoney,
  transactionBaseAmount,
} from '../lib/analytics';
import type { ConfirmationItem } from '../types/finance';

export const QueuePage: React.FC = () => {
  const {
    confirmations,
    transactions,
    categories,
    members,
    config,
    fxRates,
    confirmQueueItem,
    dismissQueueItem,
  } = useFinance();

  const [filter, setFilter] = useState<'pending' | 'resolved'>('pending');
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editCatId, setEditCatId] = useState<string>('cat-groceries');
  const [editMemberVal, setEditMemberVal] = useState<string>('ALL');

  const pending = confirmations.filter((c) => c.status === 'pending');
  const resolved = confirmations.filter((c) => c.status !== 'pending');
  const visible = filter === 'pending' ? pending : resolved;

  const getItemTxSign = (item: ConfirmationItem): 'inflow' | 'outflow' | 'mixed' => {
    const ev = transactions.filter((tx) => item.evidenceTransactionIds.includes(tx.id));
    if (ev.length === 0) return 'mixed';
    if (ev.every((tx) => tx.amount > 0)) return 'inflow';
    if (ev.every((tx) => tx.amount < 0)) return 'outflow';
    return 'mixed';
  };

  const beginEdit = (item: ConfirmationItem) => {
    setEditingId(item.id);
    const compatible = compatibleCategoriesForTransaction(
      categories,
      getItemTxSign(item),
      item.proposedCategoryId,
    );
    setEditCatId(item.proposedCategoryId ?? compatible[0]?.id ?? 'cat-groceries');
    const mem = item.proposedMemberIds;
    setEditMemberVal(!mem || mem === 'ALL' ? 'ALL' : mem[0] ?? 'ALL');
  };

  const badgeForType = (item: ConfirmationItem) => {
    switch (item.itemType) {
      case 'suspicious_txn':
        return (
          <span className="badge badge-danger">
            <AlertTriangle size={11} /> Suspicious Activity
          </span>
        );
      case 'trend_anomaly':
        return (
          <span className="badge badge-warning">
            <AlertTriangle size={11} /> Trend Deviation
          </span>
        );
      case 'new_pattern':
        return (
          <span className="badge badge-accent">
            <Sparkles size={11} /> New Pattern to Learn
          </span>
        );
      default:
        return <span className="badge badge-neutral">Needs Confirmation</span>;
    }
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
        <div className="segmented">
          <button
            type="button"
            className={`segmented-btn ${filter === 'pending' ? 'active' : ''}`}
            aria-pressed={filter === 'pending'}
            onClick={() => setFilter('pending')}
          >
            Pending Review ({pending.length})
          </button>
          <button
            type="button"
            className={`segmented-btn ${filter === 'resolved' ? 'active' : ''}`}
            aria-pressed={filter === 'resolved'}
            onClick={() => setFilter('resolved')}
          >
            Resolved ({resolved.length})
          </button>
        </div>

        <span style={{ fontSize: 12.5, color: 'var(--ink-muted)' }}>
          Confirming patterns saves rules to Household Memory so Caspar never asks twice.
        </span>
      </div>

      {visible.length === 0 ? (
        <div
          className="card"
          style={{ textAlign: 'center', padding: '40px 20px', color: 'var(--ink-secondary)' }}
        >
          <CheckCircle2 size={28} color="var(--positive)" style={{ marginBottom: 8 }} />
          <h3 style={{ fontSize: 16 }}>
            {filter === 'pending' ? 'Review queue is clear' : 'No resolved items yet'}
          </h3>
          <p style={{ fontSize: 13, color: 'var(--ink-muted)', marginTop: 4 }}>
            {filter === 'pending'
              ? 'All patterns and anomalies have been addressed. Upload a simulated statement to see fresh confirmations.'
              : 'Items you confirm or dismiss will appear here with their learning outcome.'}
          </p>
        </div>
      ) : (
        <div className="queue-list">
          {visible.map((item) => {
            const evidence = transactions.filter((tx) =>
              item.evidenceTransactionIds.includes(tx.id),
            );
            const isEditing = editingId === item.id;
            const proposedCatName =
              categories.find((c) => c.id === item.proposedCategoryId)?.name ?? 'Shopping';

            return (
              <div key={item.id} className="queue-card">
                <div className="queue-card-header">
                  <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                    <span className="queue-card-title">{item.title}</span>
                    {badgeForType(item)}
                  </div>
                  {item.status !== 'pending' && (
                    <span className="badge badge-positive" style={{ textTransform: 'capitalize' }}>
                      {item.status}
                    </span>
                  )}
                </div>

                <p className="queue-card-prompt">{item.summaryPrompt}</p>
                <p className="queue-card-rationale">{item.rationale}</p>

                {evidence.length > 0 && (
                  <div
                    style={{
                      background: 'var(--bg-canvas)',
                      border: '1px solid var(--border-hairline)',
                      borderRadius: 'var(--radius-sm)',
                      padding: '8px 12px',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 6,
                    }}
                  >
                    <div style={{ fontSize: 11, textTransform: 'uppercase', color: 'var(--ink-muted)', letterSpacing: '0.04em' }}>
                      Supporting Statement Evidence
                    </div>
                    {evidence.map((tx) => (
                      <div
                        key={tx.id}
                        style={{
                          display: 'flex',
                          justifyContent: 'space-between',
                          alignItems: 'center',
                          fontSize: 12.5,
                          gap: 10,
                        }}
                      >
                        <span>
                          <span className="mono" style={{ color: 'var(--ink-muted)', marginRight: 8 }}>
                            {tx.postedDate}
                          </span>
                          <strong>{tx.normalizedMerchant}</strong>
                          <span style={{ color: 'var(--ink-muted)', marginLeft: 8, fontSize: 11.5 }}>
                            ({tx.rawDescription})
                          </span>
                        </span>
                        <span className="num" style={{ fontWeight: 600, whiteSpace: 'nowrap' }}>
                          {formatMoney(
                            Math.abs(transactionBaseAmount(tx, config.baseCurrency, fxRates)),
                            config.baseCurrency,
                          )}
                          {tx.currency !== config.baseCurrency
                            ? ` (${formatMoney(Math.abs(tx.amount), tx.currency)})`
                            : ''}
                        </span>
                      </div>
                    ))}
                  </div>
                )}

                {item.status === 'pending' ? (
                  <>
                    {isEditing && (
                      <div
                        style={{
                          padding: 12,
                          borderRadius: 'var(--radius-sm)',
                          background: 'var(--bg-canvas)',
                          border: '1px solid var(--border-hairline)',
                          display: 'flex',
                          flexDirection: 'column',
                          gap: 10,
                        }}
                      >
                        <div className="grid-2" style={{ gap: 10 }}>
                          <label className="field">
                            <span className="field-label">Assign Category</span>
                            <select
                              className="select"
                              value={editCatId}
                              onChange={(e) => setEditCatId(e.target.value)}
                            >
                              {compatibleCategoriesForTransaction(
                                categories,
                                getItemTxSign(item),
                                item.proposedCategoryId,
                              ).map((c) => (
                                <option key={c.id} value={c.id}>
                                  {c.name}
                                </option>
                              ))}
                            </select>
                          </label>
                          <label className="field">
                            <span className="field-label">Assign Member Attribution</span>
                            <select
                              className="select"
                              value={editMemberVal}
                              onChange={(e) => setEditMemberVal(e.target.value)}
                            >
                              <option value="ALL">Shared (Household)</option>
                              {members.map((m) => (
                                <option key={m.id} value={m.id}>
                                  {m.name}
                                </option>
                              ))}
                            </select>
                          </label>
                        </div>
                        <div style={{ display: 'flex', gap: 8 }}>
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            onClick={() => {
                              confirmQueueItem(item.id, {
                                categoryId: editCatId,
                                memberIds: editMemberVal === 'ALL' ? 'ALL' : [editMemberVal],
                              });
                              setEditingId(null);
                            }}
                          >
                            <Check size={13} /> Save Edited Rule
                          </button>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => setEditingId(null)}
                          >
                            Cancel
                          </button>
                        </div>
                      </div>
                    )}

                    <div className="queue-actions">
                      {item.proposedMarkOneOff ? (
                        <>
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            onClick={() => confirmQueueItem(item.id, { markOneOff: true })}
                          >
                            <Check size={13} /> Mark as One-Off (Exclude from Baseline)
                          </button>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() =>
                              dismissQueueItem(
                                item.id,
                                `Kept inside normal ${proposedCatName} category total.`,
                              )
                            }
                          >
                            Keep in Regular {proposedCatName}
                          </button>
                        </>
                      ) : item.itemType === 'new_pattern' || item.itemType === 'low_confidence' ? (
                        <>
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            onClick={() => confirmQueueItem(item.id)}
                          >
                            <Check size={13} /> Confirm & Save to Memory
                          </button>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => beginEdit(item)}
                          >
                            <SlidersHorizontal size={13} /> Edit Category / Member
                          </button>
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            onClick={() =>
                              confirmQueueItem(item.id, {
                                markOneOff: true,
                                note: 'Treated as one-off without saving a recurring rule.',
                              })
                            }
                          >
                            One-Off Only
                          </button>
                        </>
                      ) : (
                        <>
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            onClick={() =>
                              dismissQueueItem(
                                item.id,
                                'Acknowledged as expected — baseline preserved.',
                              )
                            }
                          >
                            <Check size={13} /> Looks Expected
                          </button>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() =>
                              confirmQueueItem(item.id, {
                                markOneOff: true,
                                note: 'Flagged for follow-up & excluded from baseline.',
                              })
                            }
                          >
                            <Flag size={13} /> Flag to Investigate / Dispute
                          </button>
                        </>
                      )}
                    </div>
                  </>
                ) : (
                  <div style={{ fontSize: 12.5, color: 'var(--positive)', fontWeight: 500 }}>
                    Outcome: {item.resolvedNote}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </>
  );
};
