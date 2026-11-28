import React, { useCallback, useEffect, useId, useRef, useState } from 'react';
import { Upload, CheckCircle2, Loader2, FileText, X, AlertTriangle } from 'lucide-react';
import type { IngestResult } from '../api/client';
import { SIMULATED_STATEMENTS } from '../data/mockDataset';
import { useDialogFocusTrap } from '../lib/useDialogFocusTrap';
import { useFinance } from '../state/FinanceContext';

interface Props {
  open: boolean;
  onClose: () => void;
}

function resolveSampleIdForFile(fileName: string, fallbackSampleId: string): string {
  const lower = fileName.toLowerCase();
  if (lower.endsWith('.csv')) {
    return 'sim-wise-eur';
  }
  if (lower.includes('vanguard')) {
    return 'sim-vanguard-pdf';
  }
  return fallbackSampleId;
}

export const UploadStatementModal: React.FC<Props> = ({ open, onClose }) => {
  const { config, ingestSimulatedStatement, setActiveTab } = useFinance();
  const [selectedSampleId, setSelectedSampleId] = useState<string>(SIMULATED_STATEMENTS[0].id);
  const [droppedFileName, setDroppedFileName] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [stageIndex, setStageIndex] = useState<number>(-1); // -1 idle, 0..3 running, 4 done
  const [ingestResult, setIngestResult] = useState<IngestResult | null>(null);
  const timersRef = useRef<number[]>([]);
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const titleId = useId();

  useDialogFocusTrap(open, dialogRef);

  const clearScheduledTimers = useCallback(() => {
    timersRef.current.forEach((id) => window.clearTimeout(id));
    timersRef.current = [];
  }, []);

  const resetToPicker = useCallback(() => {
    clearScheduledTimers();
    setStageIndex(-1);
    setDroppedFileName(null);
    setIngestResult(null);
    setDragging(false);
  }, [clearScheduledTimers]);

  const resetAndClose = useCallback(() => {
    resetToPicker();
    onClose();
  }, [resetToPicker, onClose]);

  const [prevOpen, setPrevOpen] = useState(open);
  if (open !== prevOpen) {
    setPrevOpen(open);
    if (open) {
      setSelectedSampleId(SIMULATED_STATEMENTS[0].id);
      setStageIndex(-1);
      setDroppedFileName(null);
      setIngestResult(null);
      setDragging(false);
    }
  }

  useEffect(() => {
    if (!open) {
      clearScheduledTimers();
    }
    return () => clearScheduledTimers();
  }, [open, clearScheduledTimers]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') resetAndClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, resetAndClose]);

  if (!open) return null;

  const selectedSample =
    SIMULATED_STATEMENTS.find((s) => s.id === selectedSampleId) ?? SIMULATED_STATEMENTS[0];

  const steps = [
    {
      label:
        selectedSample.format === 'CSV'
          ? '1. Parsing CSV deterministically (cached institution schema)'
          : `1. Extracting PDF via ${config.llm.stages.pdfExtraction.provider}/${config.llm.stages.pdfExtraction.model}`,
    },
    { label: `2. Mathematical Reconciliation: ${selectedSample.reconciliationText}` },
    {
      label: `3. Classifying with Household Memory + ${config.llm.stages.categorization.model}`,
    },
    {
      label: `4. Running Tier 1 & Tier 2 Anomaly Engine (${config.llm.stages.anomalyReview.model})`,
    },
  ];

  const runSimulation = (sampleId: string, customName?: string) => {
    clearScheduledTimers();
    setSelectedSampleId(sampleId);
    setDroppedFileName(customName ?? null);
    setIngestResult(null);
    setStageIndex(0);

    timersRef.current = [
      window.setTimeout(() => setStageIndex(1), 420),
      window.setTimeout(() => setStageIndex(2), 900),
      window.setTimeout(() => setStageIndex(3), 1380),
      window.setTimeout(() => {
        timersRef.current = [];
        const result = ingestSimulatedStatement(sampleId, customName);
        setIngestResult(result);
        setStageIndex(4);
      }, 1820),
    ];
  };

  return (
    <div className="backdrop" onClick={resetAndClose}>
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
              Ingest Periodic Statement
            </h2>
            <p style={{ fontSize: 12.5, color: 'var(--ink-muted)', marginTop: 2 }}>
              Phase 0 Mock Pipeline — drop any PDF/CSV/OFX or pick a realistic sample below.
            </p>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={resetAndClose}
            aria-label="Close statement upload modal"
          >
            <X size={18} />
          </button>
        </div>

        {stageIndex === -1 && (
          <>
            <div
              className={`dropzone ${dragging ? 'dragging' : ''}`}
              onDragOver={(e) => {
                e.preventDefault();
                setDragging(true);
              }}
              onDragLeave={() => setDragging(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragging(false);
                const file = e.dataTransfer.files?.[0];
                if (file) {
                  runSimulation(resolveSampleIdForFile(file.name, selectedSampleId), file.name);
                }
              }}
              onClick={() => {
                const input = document.createElement('input');
                input.type = 'file';
                input.accept = '.pdf,.csv,.ofx,.qfx';
                input.onchange = () => {
                  const file = input.files?.[0];
                  if (file) {
                    runSimulation(resolveSampleIdForFile(file.name, selectedSampleId), file.name);
                  }
                };
                input.click();
              }}
            >
              <Upload size={22} style={{ color: 'var(--accent-primary)', marginBottom: 8 }} />
              <div style={{ fontWeight: 600, fontSize: 13.5 }}>
                Drop bank, credit card, or brokerage statements here
              </div>
              <div style={{ fontSize: 12, color: 'var(--ink-muted)', marginTop: 4 }}>
                Supports PDF, CSV, and OFX/QFX · PII masked before commercial LLM calls
              </div>
            </div>

            <div>
              <div className="field-label" style={{ marginBottom: 8 }}>
                Or simulate a sample statement right now:
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {SIMULATED_STATEMENTS.map((sample) => (
                  <button
                    key={sample.id}
                    type="button"
                    className="queue-card"
                    style={{
                      textAlign: 'left',
                      cursor: 'pointer',
                      padding: '12px 14px',
                      borderColor:
                        selectedSampleId === sample.id
                          ? 'var(--accent-primary)'
                          : 'var(--border-hairline)',
                      background:
                        selectedSampleId === sample.id
                          ? 'var(--accent-primary-soft)'
                          : 'var(--bg-surface)',
                    }}
                    onClick={() => setSelectedSampleId(sample.id)}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8 }}>
                      <span
                        style={{
                          fontWeight: 600,
                          fontSize: 13.5,
                          display: 'flex',
                          gap: 7,
                          alignItems: 'center',
                        }}
                      >
                        <FileText size={14} /> {sample.label}
                      </span>
                      <span className="badge badge-neutral">{sample.format}</span>
                    </div>
                    <div style={{ fontSize: 12, color: 'var(--ink-secondary)' }}>
                      {sample.summary}
                    </div>
                  </button>
                ))}
              </div>
            </div>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="button" className="btn" onClick={resetAndClose}>
                Cancel
              </button>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => runSimulation(selectedSampleId)}
              >
                Run Simulated Ingest
              </button>
            </div>
          </>
        )}

        {stageIndex >= 0 && (
          <>
            <div style={{ fontSize: 13, color: 'var(--ink-secondary)' }}>
              Processing{' '}
              <strong className="mono">{droppedFileName ?? selectedSample.fileName}</strong>
            </div>
            <div className="step-list">
              {steps.map((step, idx) => {
                const isDone = stageIndex > idx;
                const isRunning = stageIndex === idx;
                const isFinalWarning =
                  stageIndex === 4 &&
                  idx === steps.length - 1 &&
                  ingestResult !== null &&
                  !ingestResult.ingested;

                return (
                  <div
                    key={step.label}
                    className={`step-row ${isFinalWarning ? '' : isDone ? 'done' : isRunning ? 'running' : ''}`}
                    style={
                      isFinalWarning
                        ? ingestResult.duplicate
                          ? {
                              background: 'var(--warning-soft)',
                              borderColor: 'var(--warning-border)',
                            }
                          : {
                              background: 'var(--danger-soft)',
                              borderColor: 'var(--danger-border)',
                            }
                        : undefined
                    }
                  >
                    <span>{step.label}</span>
                    {isFinalWarning ? (
                      <AlertTriangle
                        size={16}
                        color={ingestResult.duplicate ? 'var(--warning)' : 'var(--danger)'}
                      />
                    ) : isDone ? (
                      <CheckCircle2 size={16} color="var(--positive)" />
                    ) : isRunning ? (
                      <Loader2 size={16} color="var(--accent-primary)" />
                    ) : (
                      <span style={{ fontSize: 11, color: 'var(--ink-muted)' }}>Queued</span>
                    )}
                  </div>
                );
              })}
            </div>

            {stageIndex === 4 && ingestResult?.ingested && (
              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  flexWrap: 'wrap',
                  gap: 8,
                  paddingTop: 6,
                }}
              >
                <span className="badge badge-positive">Verified & Committed</span>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <button
                    type="button"
                    className="btn"
                    onClick={() => {
                      resetAndClose();
                      setActiveTab('queue');
                    }}
                  >
                    Review New Confirmation
                  </button>
                  <button type="button" className="btn btn-primary" onClick={resetAndClose}>
                    Done
                  </button>
                </div>
              </div>
            )}

            {stageIndex === 4 && ingestResult?.duplicate && (
              <>
                <div
                  role="status"
                  style={{
                    padding: '12px 14px',
                    borderRadius: 'var(--radius-md)',
                    background: 'var(--warning-soft)',
                    border: '1px solid var(--warning-border)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 4,
                  }}
                >
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: 7,
                      fontWeight: 600,
                      fontSize: 13,
                      color: 'var(--warning)',
                    }}
                  >
                    <AlertTriangle size={15} />
                    Already Ingested — Duplicate Skipped
                  </div>
                  <p style={{ fontSize: 12.5, color: 'var(--ink-secondary)' }}>
                    {ingestResult.toast ??
                      `"${droppedFileName ?? selectedSample.fileName}" was already ingested.`}{' '}
                    Existing transactions, holdings, and confirmations remain unchanged.
                  </p>
                </div>
                <div
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    flexWrap: 'wrap',
                    gap: 8,
                    paddingTop: 6,
                  }}
                >
                  <span className="badge badge-warning">Already Ingested · Skipped</span>
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                    <button type="button" className="btn" onClick={resetToPicker}>
                      Choose Another Sample
                    </button>
                    <button type="button" className="btn btn-primary" onClick={resetAndClose}>
                      Close
                    </button>
                  </div>
                </div>
              </>
            )}

            {stageIndex === 4 && ingestResult && !ingestResult.ingested && !ingestResult.duplicate && (
              <>
                <div
                  role="status"
                  style={{
                    padding: '12px 14px',
                    borderRadius: 'var(--radius-md)',
                    background: 'var(--danger-soft)',
                    border: '1px solid var(--danger-border)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 4,
                  }}
                >
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: 7,
                      fontWeight: 600,
                      fontSize: 13,
                      color: 'var(--danger)',
                    }}
                  >
                    <AlertTriangle size={15} />
                    Statement Could Not Be Ingested
                  </div>
                  <p style={{ fontSize: 12.5, color: 'var(--ink-secondary)' }}>
                    {ingestResult.toast ??
                      'Unable to ingest this statement. No account data was modified.'}
                  </p>
                </div>
                <div
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    paddingTop: 6,
                  }}
                >
                  <span className="badge badge-danger">Not Ingested</span>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <button type="button" className="btn" onClick={resetToPicker}>
                      Choose Another Sample
                    </button>
                    <button type="button" className="btn btn-primary" onClick={resetAndClose}>
                      Close
                    </button>
                  </div>
                </div>
              </>
            )}
          </>
        )}
      </div>
    </div>
  );
};
