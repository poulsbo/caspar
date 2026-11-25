import React, { useEffect, useId, useRef, useState } from 'react';
import { X } from 'lucide-react';
import { MAX_LIFE_EVENT_VALUATION } from '../api/mockApiClient';
import { useDialogFocusTrap } from '../lib/useDialogFocusTrap';
import { useFinance } from '../state/FinanceContext';
import type { CurrencyCode, LifeEventType } from '../types/finance';

interface Props {
  open: boolean;
  onClose: () => void;
}

const DEFAULT_TITLE = 'Purchase of Family EV (Rivian R1S)';
const DEFAULT_EVENT_DATE = '2026-11-24';
const DEFAULT_EVENT_TYPE: LifeEventType = 'vehicle';
const DEFAULT_ASSET_NAME = '2026 Rivian R1S';
const DEFAULT_ASSET_VALUE = '72000';
const DEFAULT_LOAN_NAME = 'Auto Loan (4.9%)';
const DEFAULT_LOAN_VALUE = '45000';
const DEFAULT_NOTES =
  '$27,000 down payment excluded from monthly operating cash-flow baseline.';

function parseValuationInput(
  raw: string,
  label: string,
): { value?: number; error?: string } {
  const trimmed = raw.trim();
  if (!trimmed) return { value: undefined };
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed) || parsed < 0 || parsed > MAX_LIFE_EVENT_VALUATION) {
    return {
      error: `${label} must be a finite number between 0 and 1,000,000,000,000.`,
    };
  }
  return { value: parsed === 0 ? undefined : parsed };
}

export const AddLifeEventModal: React.FC<Props> = ({ open, onClose }) => {
  const { config, addLifeEvent, showToast } = useFinance();
  const [title, setTitle] = useState(DEFAULT_TITLE);
  const [eventDate, setEventDate] = useState(DEFAULT_EVENT_DATE);
  const [eventType, setEventType] = useState<LifeEventType>(DEFAULT_EVENT_TYPE);
  const [currency, setCurrency] = useState<CurrencyCode>(config.baseCurrency);
  const [assetName, setAssetName] = useState(DEFAULT_ASSET_NAME);
  const [assetValue, setAssetValue] = useState(DEFAULT_ASSET_VALUE);
  const [loanName, setLoanName] = useState(DEFAULT_LOAN_NAME);
  const [loanValue, setLoanValue] = useState(DEFAULT_LOAN_VALUE);
  const [notes, setNotes] = useState(DEFAULT_NOTES);
  const [validationError, setValidationError] = useState<string | null>(null);
  const submittingRef = useRef(false);
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const titleId = useId();

  useDialogFocusTrap(open, dialogRef);

  const [prevOpen, setPrevOpen] = useState(open);
  if (open !== prevOpen) {
    setPrevOpen(open);
    if (open) {
      setTitle(DEFAULT_TITLE);
      setEventDate(DEFAULT_EVENT_DATE);
      setEventType(DEFAULT_EVENT_TYPE);
      setCurrency(config.baseCurrency);
      setAssetName(DEFAULT_ASSET_NAME);
      setAssetValue(DEFAULT_ASSET_VALUE);
      setLoanName(DEFAULT_LOAN_NAME);
      setLoanValue(DEFAULT_LOAN_VALUE);
      setNotes(DEFAULT_NOTES);
      setValidationError(null);
    }
  }

  useEffect(() => {
    if (open) {
      submittingRef.current = false;
    }
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (submittingRef.current) return;
    if (!title.trim()) return;

    const assetCheck = parseValuationInput(assetValue, 'Initial Valuation');
    if (assetCheck.error) {
      setValidationError(assetCheck.error);
      showToast(assetCheck.error);
      return;
    }

    const loanCheck = parseValuationInput(loanValue, 'Loan Balance');
    if (loanCheck.error) {
      setValidationError(loanCheck.error);
      showToast(loanCheck.error);
      return;
    }

    setValidationError(null);
    submittingRef.current = true;
    addLifeEvent({
      title: title.trim(),
      eventDate,
      eventType,
      currency,
      assetName: assetName.trim() || undefined,
      assetValue: assetCheck.value,
      loanName: loanName.trim() || undefined,
      loanValue: loanCheck.value,
      notes: notes.trim(),
    });
    onClose();
  };

  return (
    <div className="backdrop" onClick={onClose}>
      <div
        ref={dialogRef}
        tabIndex={-1}
        className="modal"
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}>
          <div>
            <h2 id={titleId} style={{ fontSize: 19 }}>
              Record One-Off Life Event
            </h2>
            <p style={{ fontSize: 12.5, color: 'var(--ink-muted)', marginTop: 2 }}>
              Add a home purchase, vehicle, renovation, or windfall without distorting monthly
              spending baselines.
            </p>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={onClose}
            aria-label="Close life event modal"
          >
            <X size={18} />
          </button>
        </div>

        <form onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          <label className="field">
            <span className="field-label">Event Title</span>
            <input
              className="input"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              required
            />
          </label>

          <div className="grid-3" style={{ gap: 10 }}>
            <label className="field">
              <span className="field-label">Event Type</span>
              <select
                className="select"
                value={eventType}
                onChange={(e) => setEventType(e.target.value as LifeEventType)}
              >
                <option value="home_purchase">Home Purchase</option>
                <option value="vehicle">Vehicle</option>
                <option value="renovation">Renovation</option>
                <option value="windfall">Windfall / Equity Vest</option>
                <option value="other">Other</option>
              </select>
            </label>
            <label className="field">
              <span className="field-label">Date</span>
              <input
                type="date"
                className="input"
                value={eventDate}
                onChange={(e) => setEventDate(e.target.value)}
              />
            </label>
            <label className="field">
              <span className="field-label">Currency</span>
              <select
                className="select"
                value={currency}
                onChange={(e) => setCurrency(e.target.value as CurrencyCode)}
              >
                <option value="USD">USD</option>
                <option value="EUR">EUR</option>
                <option value="GBP">GBP</option>
                <option value="CAD">CAD</option>
              </select>
            </label>
          </div>

          <div className="grid-2" style={{ gap: 10 }}>
            <label className="field">
              <span className="field-label">Asset Created (Optional)</span>
              <input
                className="input"
                value={assetName}
                onChange={(e) => setAssetName(e.target.value)}
                placeholder="e.g. 123 Oak St"
              />
            </label>
            <label className="field">
              <span className="field-label">Initial Valuation</span>
              <input
                type="number"
                min="0"
                step="any"
                className="input num"
                value={assetValue}
                onChange={(e) => {
                  setAssetValue(e.target.value);
                  if (validationError) setValidationError(null);
                }}
              />
            </label>
          </div>

          <div className="grid-2" style={{ gap: 10 }}>
            <label className="field">
              <span className="field-label">Linked Loan / Liability (Optional)</span>
              <input
                className="input"
                value={loanName}
                onChange={(e) => setLoanName(e.target.value)}
                placeholder="e.g. Mortgage"
              />
            </label>
            <label className="field">
              <span className="field-label">Loan Balance</span>
              <input
                type="number"
                min="0"
                step="any"
                className="input num"
                value={loanValue}
                onChange={(e) => {
                  setLoanValue(e.target.value);
                  if (validationError) setValidationError(null);
                }}
              />
            </label>
          </div>

          {validationError && (
            <div
              role="alert"
              style={{
                padding: '9px 12px',
                borderRadius: 'var(--radius-sm)',
                background: 'var(--danger-soft)',
                border: '1px solid var(--danger-border)',
                color: 'var(--danger)',
                fontSize: 12.5,
              }}
            >
              {validationError}
            </div>
          )}

          <label className="field">
            <span className="field-label">Context Note (Added to Household Memory)</span>
            <textarea
              className="input"
              rows={2}
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
            />
          </label>

          <div
            style={{
              display: 'flex',
              justifyContent: 'flex-end',
              gap: 8,
              marginTop: 4,
              flexWrap: 'wrap',
            }}
          >
            <button type="button" className="btn" onClick={onClose}>
              Cancel
            </button>
            <button type="submit" className="btn btn-primary">
              Record Event & Update Net Worth
            </button>
          </div>
        </form>
      </div>
    </div>
  );
};
