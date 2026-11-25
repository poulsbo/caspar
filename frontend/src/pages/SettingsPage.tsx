import React, { useState } from 'react';
import { RefreshCw, Save, CheckCircle2, Cpu, AlertTriangle, Info } from 'lucide-react';
import { MAX_FX_RATE, MIN_FX_RATE } from '../api/mockApiClient';
import { useFinance } from '../state/FinanceContext';
import type {
  CurrencyCode,
  LlmConfig,
  LlmModelSpec,
  ReconciliationStatus,
} from '../types/finance';

const PROVIDER_MODELS: Record<LlmModelSpec['provider'], string[]> = {
  anthropic: ['claude-sonnet-4-5', 'claude-haiku-4-5'],
  gemini: ['gemini-2.5-flash', 'gemini-2.5-pro'],
  openai: ['gpt-4o', 'gpt-4o-mini'],
  openrouter: ['anthropic/claude-sonnet-4.5', 'google/gemini-2.5-flash', 'deepseek/deepseek-v3'],
  ollama: ['qwen2.5:14b', 'llama3.3:70b', 'mistral-small:24b'],
};

function renderReconciliationBadge(status: ReconciliationStatus, delta: number) {
  switch (status) {
    case 'verified':
      return (
        <span className="badge badge-positive">
          <CheckCircle2 size={11} /> Verified
        </span>
      );
    case 'mismatch':
      return (
        <span
          className="badge badge-danger"
          title={delta !== 0 ? `Reconciliation delta: ${delta}` : undefined}
        >
          <AlertTriangle size={11} /> Mismatch
        </span>
      );
    case 'manual':
      return (
        <span className="badge badge-warning">
          <Info size={11} /> Manual
        </span>
      );
  }
}

export const SettingsPage: React.FC = () => {
  const {
    config,
    fxRates,
    statements,
    accounts,
    updateBaseCurrency,
    updateFxRate,
    updateLlmConfig,
    rerunLatestBatchWithCurrentModel,
    showToast,
  } = useFinance();

  const [draftLlm, setDraftLlm] = useState<LlmConfig>(config.llm);
  const [editingRates, setEditingRates] = useState<Record<string, string>>({});

  const updateStage = (
    stage: keyof LlmConfig['stages'],
    field: keyof LlmModelSpec,
    value: string,
  ) => {
    setDraftLlm((prev) => {
      const curr = prev.stages[stage];
      if (field === 'provider') {
        const provider = value as LlmModelSpec['provider'];
        return {
          ...prev,
          stages: {
            ...prev.stages,
            [stage]: {
              provider,
              model: PROVIDER_MODELS[provider][0],
              baseUrl: provider === 'ollama' ? 'http://localhost:11434/v1' : undefined,
            },
          },
        };
      }
      return {
        ...prev,
        stages: {
          ...prev.stages,
          [stage]: { ...curr, [field]: value },
        },
      };
    });
  };

  const visibleFx = fxRates.filter((r) => r.toCurrency === 'USD');

  const handleSaveLlm = () => {
    updateLlmConfig(draftLlm);
  };

  const handleRerun = () => {
    rerunLatestBatchWithCurrentModel(draftLlm.stages.categorization.model);
  };

  return (
    <>
      {/* Pluggable LLM Provider Adapter */}
      <div className="card">
        <div className="card-header">
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <Cpu size={16} color="var(--accent-primary)" />
              <h2 className="card-title">Pluggable LLM Adapter (LiteLLM Per-Stage Routing)</h2>
            </div>
            <p className="card-subtitle">
              Swap freely between commercial zero-retention APIs and local Ollama / LM Studio
              endpoints. Household Memory transfers automatically across providers.
            </p>
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <button type="button" className="btn btn-sm" onClick={handleRerun}>
              <RefreshCw size={13} /> Re-Run Nov Batch with Current Model
            </button>
            <button type="button" className="btn btn-primary btn-sm" onClick={handleSaveLlm}>
              <Save size={13} /> Save Routing
            </button>
          </div>
        </div>

        <div className="grid-3" style={{ gap: 14 }}>
          {(
            [
              {
                key: 'pdfExtraction',
                title: '1. PDF Statement Extraction',
                desc: 'Multimodal model for parsing complex bank & brokerage PDFs.',
              },
              {
                key: 'categorization',
                title: '2. Categorization & Attribution',
                desc: 'Fast, low-cost model for classifying novel transactions with Household Memory.',
              },
              {
                key: 'anomalyReview',
                title: '3. Semantic Anomaly & Digest',
                desc: 'Reviews duplicate/suspicious charges and writes monthly narrative summaries.',
              },
            ] as const
          ).map((stage) => {
            const spec = draftLlm.stages[stage.key];
            return (
              <div
                key={stage.key}
                style={{
                  padding: 14,
                  borderRadius: 'var(--radius-md)',
                  border: '1px solid var(--border-hairline)',
                  background: 'var(--bg-canvas)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 10,
                }}
              >
                <div>
                  <div style={{ fontWeight: 600, fontSize: 13.5 }}>{stage.title}</div>
                  <div style={{ fontSize: 12, color: 'var(--ink-muted)', marginTop: 2 }}>
                    {stage.desc}
                  </div>
                </div>

                <label className="field">
                  <span className="field-label">Provider</span>
                  <select
                    className="select"
                    value={spec.provider}
                    onChange={(e) => updateStage(stage.key, 'provider', e.target.value)}
                  >
                    <option value="anthropic">Anthropic</option>
                    <option value="gemini">Google Gemini</option>
                    <option value="openai">OpenAI</option>
                    <option value="openrouter">OpenRouter</option>
                    <option value="ollama">Ollama / Local OpenAI-Compat</option>
                  </select>
                </label>

                <label className="field">
                  <span className="field-label">Model</span>
                  <select
                    className="select mono"
                    value={spec.model}
                    onChange={(e) => updateStage(stage.key, 'model', e.target.value)}
                  >
                    {PROVIDER_MODELS[spec.provider].map((m) => (
                      <option key={m} value={m}>
                        {m}
                      </option>
                    ))}
                  </select>
                </label>

                {spec.provider === 'ollama' && (
                  <label className="field">
                    <span className="field-label">Local Base URL</span>
                    <input
                      className="input mono"
                      value={spec.baseUrl ?? 'http://localhost:11434/v1'}
                      onChange={(e) => updateStage(stage.key, 'baseUrl', e.target.value)}
                    />
                  </label>
                )}
              </div>
            );
          })}
        </div>
      </div>

      {/* Multi-Currency & Cached FX Rates */}
      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Household Reporting Currency</h2>
              <p className="card-subtitle">
                Switching base currency recalculates every dashboard live while keeping native
                statement figures intact.
              </p>
            </div>
          </div>

          <div className="segmented">
            {(['USD', 'EUR', 'GBP', 'CAD'] as CurrencyCode[]).map((cur) => (
              <button
                key={cur}
                type="button"
                className={`segmented-btn ${config.baseCurrency === cur ? 'active' : ''}`}
                aria-pressed={config.baseCurrency === cur}
                onClick={() => updateBaseCurrency(cur)}
              >
                {cur}
              </button>
            ))}
          </div>

          <div className="divider" style={{ margin: '18px 0 14px' }} />

          <div style={{ fontWeight: 600, fontSize: 13.5, marginBottom: 10 }}>
            Cached FX Rates (vs. USD Pivot)
          </div>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Pair</th>
                  <th>Source</th>
                  <th className="text-right">Rate</th>
                  <th className="text-right">Action</th>
                </tr>
              </thead>
              <tbody>
                {visibleFx.map((r) => {
                  const key = `${r.fromCurrency}-${r.toCurrency}`;
                  const draft = editingRates[key] ?? String(r.rate);
                  return (
                    <tr key={key}>
                      <td className="mono" style={{ fontWeight: 600 }}>
                        1 {r.fromCurrency} → {r.toCurrency}
                      </td>
                      <td>
                        <span className="badge badge-neutral">{r.source}</span>
                      </td>
                      <td className="text-right">
                        <input
                          type="number"
                          step="0.01"
                          className="input mono"
                          style={{ width: 92, textAlign: 'right', padding: '4px 8px' }}
                          value={draft}
                          onChange={(e) =>
                            setEditingRates((prev) => ({ ...prev, [key]: e.target.value }))
                          }
                        />
                      </td>
                      <td className="text-right">
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => {
                            const trimmed = draft.trim();
                            if (!trimmed) {
                              showToast('FX rate must be a positive number.');
                              return;
                            }
                            const val = Number(trimmed);
                            if (!Number.isFinite(val) || val <= 0) {
                              showToast('FX rate must be a positive number.');
                              return;
                            }
                            if (val < MIN_FX_RATE || val > MAX_FX_RATE) {
                              showToast('FX rate must be between 0.000001 and 1,000,000.');
                              return;
                            }
                            updateFxRate(r.fromCurrency, r.toCurrency, val);
                          }}
                        >
                          Update
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>

        {/* Statement Ingest & Model Provenance Log */}
        <div className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Recent Statements & Reconciliation Log</h2>
              <p className="card-subtitle">
                Every ingested statement records its mathematical verification status and model
                provenance.
              </p>
            </div>
          </div>

          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>File</th>
                  <th>Account</th>
                  <th>Parser / Model</th>
                  <th className="text-right">Status</th>
                </tr>
              </thead>
              <tbody>
                {statements.map((st) => {
                  const acc = accounts.find((a) => a.id === st.accountId);
                  return (
                    <tr key={st.id}>
                      <td className="mono" style={{ fontSize: 12 }}>
                        {st.fileName}
                      </td>
                      <td style={{ fontSize: 12.5 }}>{acc?.name ?? st.accountId}</td>
                      <td className="mono" style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                        {st.llmModel}
                      </td>
                      <td className="text-right">
                        {renderReconciliationBadge(st.reconciliationStatus, st.reconciliationDelta)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </>
  );
};
