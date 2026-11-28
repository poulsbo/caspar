import React, { useCallback, useEffect, useRef, useState } from 'react';
import { X, Sparkles, Check, BookmarkPlus } from 'lucide-react';
import { useFinance } from '../state/FinanceContext';
import {
  type CategoryBehaviorItem,
  compatibleCategoriesForTransaction,
  effectiveCategoryId,
  effectiveMemberIds,
  formatMemberAttribution,
  formatMoney,
  formatMonthLabel,
  matchesMemberFilter,
  transactionBaseAmount,
} from '../lib/analytics';
import { useDialogFocusTrap } from '../lib/useDialogFocusTrap';
import type { Transaction } from '../types/finance';

interface Props {
  item: CategoryBehaviorItem | null;
  onClose: () => void;
}

export const CategoryEvidenceDrawer: React.FC<Props> = ({ item, onClose }) => {
  const {
    transactions,
    categories,
    members,
    accounts,
    config,
    fxRates,
    activeMonth,
    memberFilter,
    includeOneOffs,
    applyRuleOverride,
    applyItemOverride,
  } = useFinance();

  const [editingTxId, setEditingTxId] = useState<string | null>(null);
  const [editCatId, setEditCatId] = useState<string>('');
  const [editMemberVal, setEditMemberVal] = useState<string>('ALL');
  const [editOneOff, setEditOneOff] = useState<boolean>(false);
  const drawerRef = useRef<HTMLElement | null>(null);
  const isOpen = Boolean(item);

  useDialogFocusTrap(isOpen, drawerRef);

  const handleClose = useCallback(() => {
    setEditingTxId(null);
    onClose();
  }, [onClose]);

  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') handleClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isOpen, handleClose]);

  if (!item) return null;

  const isTxOneOff = (tx: Transaction): boolean =>
    tx.isOneOffException || Boolean(tx.lifeEventId);

  const evidenceTxns = transactions
    .filter((tx) => {
      if (tx.monthKey !== activeMonth || tx.isInternalTransfer) return false;
      if (tx.amount >= 0) return false;
      if (effectiveCategoryId(tx) !== item.category.id) return false;
      return matchesMemberFilter(effectiveMemberIds(tx), memberFilter);
    })
    .sort((a, b) => b.postedDate.localeCompare(a.postedDate));

  const excludedOneOffTxns = includeOneOffs
    ? []
    : evidenceTxns.filter((tx) => isTxOneOff(tx));
  const countedItemCount = evidenceTxns.length - excludedOneOffTxns.length;

  const startEdit = (tx: Transaction) => {
    setEditingTxId(tx.id);
    setEditCatId(effectiveCategoryId(tx));
    const mem = effectiveMemberIds(tx);
    setEditMemberVal(mem === 'ALL' ? 'ALL' : mem[0] ?? 'ALL');
    setEditOneOff(tx.isOneOffException);
  };

  const resolveMemberVal = (val: string): string[] | 'ALL' =>
    val === 'ALL' ? 'ALL' : [val];

  return (
    <div className="drawer-backdrop" onClick={handleClose}>
      <aside
        ref={drawerRef}
        tabIndex={-1}
        className="drawer"
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label={`${item.category.name} underlying evidence`}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
          <div>
            <span className="badge badge-neutral" style={{ marginBottom: 6 }}>
              Evidence Drill-Down · {formatMonthLabel(activeMonth)}
            </span>
            <h2 style={{ fontSize: 21 }}>{item.category.name}</h2>
            <p style={{ fontSize: 13, color: 'var(--ink-muted)', marginTop: 4 }}>
              Read-only evidence supporting aggregate category behavior. Override a rule once to
              teach Household Memory, or mark an individual item as a one-off exception.
            </p>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={handleClose}
            aria-label="Close drawer"
          >
            <X size={18} />
          </button>
        </div>

        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(3, 1fr)',
            gap: 10,
            padding: 14,
            borderRadius: 'var(--radius-md)',
            background: 'var(--bg-canvas)',
            border: '1px solid var(--border-hairline)',
          }}
        >
          <div>
            <div className="kpi-label">Current</div>
            <div className="kpi-value-sm num">
              {formatMoney(item.currentAmount, config.baseCurrency)}
            </div>
            {includeOneOffs && evidenceTxns.some(isTxOneOff) && (
              <div style={{ fontSize: 11, color: 'var(--ink-muted)', marginTop: 3 }}>
                Includes one-off events
              </div>
            )}
          </div>
          <div>
            <div className="kpi-label">Typical Band</div>
            <div className="kpi-value-sm num" style={{ fontSize: 16, marginTop: 8 }}>
              {item.medianAmount > 0
                ? `${formatMoney(item.bandLow, config.baseCurrency)}–${formatMoney(item.bandHigh, config.baseCurrency)}`
                : 'Building history'}
            </div>
          </div>
          <div>
            <div className="kpi-label">Items</div>
            <div className="kpi-value-sm num">{countedItemCount}</div>
            {excludedOneOffTxns.length > 0 && (
              <div style={{ fontSize: 11, color: 'var(--warning)', marginTop: 3 }} className="num">
                + {excludedOneOffTxns.length} excluded one-off (
                {formatMoney(item.excludedOneOffTotal, config.baseCurrency)})
              </div>
            )}
          </div>
        </div>

        {item.memberSplit.length > 0 && (
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
            <span style={{ fontSize: 12, color: 'var(--ink-muted)' }}>Attribution split:</span>
            {item.memberSplit.map((s) => (
              <span key={s.label} className="badge badge-neutral num">
                <span className="member-dot" style={{ background: s.color }} />
                {s.label}: {formatMoney(s.amount, config.baseCurrency)}
              </span>
            ))}
          </div>
        )}

        <div className="divider" />

        {evidenceTxns.length === 0 ? (
          <div
            style={{
              padding: '24px 16px',
              textAlign: 'center',
              background: 'var(--bg-canvas)',
              borderRadius: 'var(--radius-md)',
              border: '1px solid var(--border-hairline)',
              color: 'var(--ink-secondary)',
            }}
          >
            <div style={{ fontWeight: 600, fontSize: 13.5, color: 'var(--ink-primary)' }}>
              No transactions in {formatMonthLabel(activeMonth)}
            </div>
            <p style={{ fontSize: 12.5, color: 'var(--ink-muted)', marginTop: 4 }}>
              This category appears because it has prior spending history for the current member
              filter.
            </p>
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            {evidenceTxns.map((tx) => {
              const acc = accounts.find((a) => a.id === tx.accountId);
              const baseAmt = Math.abs(transactionBaseAmount(tx, config.baseCurrency, fxRates));
              const isOverridden = Boolean(tx.overrideCategoryId || tx.overrideMemberIds);
              const isEditing = editingTxId === tx.id;
              const txIsOneOff = isTxOneOff(tx);
              const isLifeEventTx = Boolean(tx.lifeEventId);
              const oneOffChanged = editOneOff !== tx.isOneOffException;
              const ruleOverrideDisabled = isLifeEventTx || editOneOff || oneOffChanged;
              const ruleDisabledReason = isLifeEventTx
                ? 'Life-event transactions are one-off items — use “Override This Item Only” to edit category or member attribution.'
                : editOneOff
                  ? 'One-off exceptions apply to this item only — use “Override This Item Only”, or uncheck to save a merchant rule.'
                  : 'Changing the one-off flag applies to this item only — click “Override This Item Only” to apply.';

              return (
                <div
                  key={tx.id}
                  style={{
                    border: '1px solid var(--border-hairline)',
                    borderRadius: 'var(--radius-md)',
                    padding: '12px 14px',
                    background: txIsOneOff ? 'var(--bg-canvas)' : 'var(--bg-surface)',
                  }}
                >
                  <div
                    style={{
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'flex-start',
                      gap: 10,
                    }}
                  >
                    <div>
                      <div style={{ fontWeight: 600, fontSize: 13.5 }}>{tx.normalizedMerchant}</div>
                      <div
                        className="mono"
                        style={{ fontSize: 11.5, color: 'var(--ink-muted)', marginTop: 2 }}
                      >
                        {tx.postedDate} · {acc?.name}
                        {tx.cardMemberHint ? ` (••${tx.cardMemberHint})` : ''}
                      </div>
                    </div>
                    <div style={{ textAlign: 'right' }}>
                      <div className="num" style={{ fontWeight: 600, fontSize: 14 }}>
                        {formatMoney(baseAmt, config.baseCurrency)}
                      </div>
                      {tx.currency !== config.baseCurrency && (
                        <div className="mono" style={{ fontSize: 11, color: 'var(--ink-muted)' }}>
                          {formatMoney(Math.abs(tx.amount), tx.currency)} native
                        </div>
                      )}
                    </div>
                  </div>

                  <div
                    style={{
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      marginTop: 10,
                      gap: 8,
                      flexWrap: 'wrap',
                    }}
                  >
                    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                      <span className="badge badge-neutral">
                        {formatMemberAttribution(effectiveMemberIds(tx), members)}
                      </span>
                      {txIsOneOff && (
                        <span className="badge badge-warning">
                          {includeOneOffs ? 'One-Off (Included)' : 'One-Off (Excluded from Baseline)'}
                        </span>
                      )}
                      {isOverridden ? (
                        <span className="badge badge-positive">Manual Override</span>
                      ) : (
                        <span className="badge badge-accent">
                          <Sparkles size={11} /> {tx.aiModel} ({Math.round(tx.aiConfidence * 100)}%)
                        </span>
                      )}
                    </div>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => (isEditing ? setEditingTxId(null) : startEdit(tx))}
                    >
                      {isEditing ? 'Cancel' : 'Override'}
                    </button>
                  </div>

                  {isEditing && (
                    <div
                      style={{
                        marginTop: 12,
                        paddingTop: 12,
                        borderTop: '1px solid var(--border-hairline)',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 10,
                      }}
                    >
                      <div className="grid-2" style={{ gap: 10 }}>
                        <label className="field">
                          <span className="field-label">Category</span>
                          <select
                            className="select"
                            value={editCatId}
                            onChange={(e) => setEditCatId(e.target.value)}
                          >
                            {compatibleCategoriesForTransaction(
                              categories,
                              tx.amount > 0 ? 'inflow' : 'outflow',
                              effectiveCategoryId(tx),
                            ).map((c) => (
                              <option key={c.id} value={c.id}>
                                {c.name}
                              </option>
                            ))}
                          </select>
                        </label>
                        <label className="field">
                          <span className="field-label">Attribution</span>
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

                      <div
                        style={{
                          background: 'var(--bg-canvas)',
                          border: '1px solid var(--border-hairline)',
                          borderRadius: 'var(--radius-sm)',
                          padding: '8px 10px',
                          display: 'flex',
                          flexDirection: 'column',
                          gap: 4,
                        }}
                      >
                        <label
                          style={{
                            display: 'flex',
                            alignItems: 'center',
                            gap: 8,
                            fontSize: 12.5,
                            color: isLifeEventTx ? 'var(--ink-muted)' : 'var(--ink-secondary)',
                            cursor: isLifeEventTx ? 'not-allowed' : 'pointer',
                          }}
                        >
                          <input
                            type="checkbox"
                            checked={isLifeEventTx ? true : editOneOff}
                            disabled={isLifeEventTx}
                            onChange={(e) => setEditOneOff(e.target.checked)}
                          />
                          Mark as One-Off exception (this item only — exclude from monthly baseline)
                        </label>
                        {isLifeEventTx && (
                          <div style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                            Linked to a Life Event (always excluded from baseline unless “Include
                            One-Off Events” is enabled).
                          </div>
                        )}
                      </div>

                      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                        <button
                          type="button"
                          className={`btn btn-sm ${ruleOverrideDisabled ? '' : 'btn-primary'}`}
                          disabled={ruleOverrideDisabled}
                          title={
                            ruleOverrideDisabled
                              ? ruleDisabledReason
                              : 'Update all transactions for this merchant and save to Household Memory'
                          }
                          onClick={() => {
                            applyRuleOverride(
                              tx.normalizedMerchant,
                              editCatId,
                              resolveMemberVal(editMemberVal),
                            );
                            setEditingTxId(null);
                          }}
                        >
                          <BookmarkPlus size={13} /> Save Rule for All “{tx.normalizedMerchant}”
                        </button>
                        <button
                          type="button"
                          className={`btn btn-sm ${ruleOverrideDisabled ? 'btn-primary' : ''}`}
                          onClick={() => {
                            applyItemOverride(tx.id, {
                              categoryId: editCatId,
                              memberIds: resolveMemberVal(editMemberVal),
                              isOneOffException: editOneOff,
                            });
                            setEditingTxId(null);
                          }}
                        >
                          <Check size={13} /> Override This Item Only
                        </button>
                      </div>

                      {ruleOverrideDisabled && (
                        <div style={{ fontSize: 11.5, color: 'var(--warning)' }}>
                          {ruleDisabledReason}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </aside>
    </div>
  );
};
