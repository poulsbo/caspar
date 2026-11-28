import React, { useState } from 'react';
import { Plus, Trash2, Code2, Home } from 'lucide-react';
import { useFinance } from '../state/FinanceContext';
import { formatMemberAttribution } from '../lib/analytics';

interface Props {
  onOpenLifeEvent: () => void;
}

export const MemoryPage: React.FC<Props> = ({ onOpenLifeEvent }) => {
  const {
    memoryRules,
    lifeEvents,
    categories,
    members,
    accounts,
    config,
    toggleMemoryRule,
    deleteMemoryRule,
    addMemoryRule,
  } = useFinance();

  const [showPromptPreview, setShowPromptPreview] = useState(false);
  const [pattern, setPattern] = useState('');
  const [categoryId, setCategoryId] = useState('cat-groceries');
  const [memberVal, setMemberVal] = useState('ALL');

  const handleAddRule = (e: React.FormEvent) => {
    e.preventDefault();
    if (!pattern.trim()) return;
    const catName = categories.find((c) => c.id === categoryId)?.name ?? 'Category';
    const memberIds = memberVal === 'ALL' ? 'ALL' : [memberVal];
    addMemoryRule({
      ruleType: 'merchant_map',
      patternOrKey: pattern.trim(),
      description: `Always classify ${pattern.trim()} as ${catName} (${formatMemberAttribution(memberIds, members)}).`,
      categoryId,
      memberIds,
      source: 'user_confirmed',
    });
    setPattern('');
  };

  const compiledMemoryJson = JSON.stringify(
    {
      base_currency: config.baseCurrency,
      household_members: members.map((m) => ({ id: m.id, name: m.name, role: m.role })),
      accounts: accounts.map((a) => ({
        id: a.id,
        name: a.name,
        currency: a.currency,
        card_hints: a.cardHints,
      })),
      active_rules: memoryRules
        .filter((r) => r.active)
        .map((r) => ({
          type: r.ruleType,
          match: r.patternOrKey,
          category: categories.find((c) => c.id === r.categoryId)?.name,
          members: r.memberIds ? formatMemberAttribution(r.memberIds, members) : undefined,
          expected_band: r.expectedBand,
        })),
      life_events: lifeEvents.map((le) => ({
        title: le.title,
        date: le.eventDate,
        type: le.eventType,
      })),
    },
    null,
    2,
  );

  return (
    <>
      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">Transparent Household Memory</h2>
            <p className="card-subtitle">
              Instead of opaque model fine-tuning, Caspar compiles these plain-English rules into a
              compact prompt context (~1,100 tokens). Everything you teach transfers instantly if
              you switch LLM providers.
            </p>
          </div>
          <button
            type="button"
            className="btn btn-sm"
            aria-expanded={showPromptPreview}
            onClick={() => setShowPromptPreview(!showPromptPreview)}
          >
            <Code2 size={14} /> {showPromptPreview ? 'Hide' : 'Inspect'} Compiled Prompt JSON
          </button>
        </div>

        {showPromptPreview && (
          <pre
            className="mono"
            style={{
              background: 'var(--bg-canvas)',
              border: '1px solid var(--border-hairline)',
              borderRadius: 'var(--radius-md)',
              padding: 14,
              fontSize: 11.5,
              overflowX: 'auto',
              maxHeight: 280,
              marginBottom: 16,
              color: 'var(--ink-secondary)',
            }}
          >
            {compiledMemoryJson}
          </pre>
        )}

        {/* Quick Add Rule */}
        <form
          onSubmit={handleAddRule}
          style={{
            display: 'flex',
            gap: 10,
            flexWrap: 'wrap',
            alignItems: 'flex-end',
            padding: 14,
            borderRadius: 'var(--radius-md)',
            background: 'var(--bg-canvas)',
            border: '1px solid var(--border-hairline)',
            marginBottom: 16,
          }}
        >
          <label className="field" style={{ flex: '1 1 200px' }}>
            <span className="field-label">Merchant or Pattern</span>
            <input
              className="input"
              placeholder="e.g. Whole Foods, Equinox, Acme Payroll"
              value={pattern}
              onChange={(e) => setPattern(e.target.value)}
            />
          </label>
          <label className="field" style={{ minWidth: 165 }}>
            <span className="field-label">Category</span>
            <select
              className="select"
              value={categoryId}
              onChange={(e) => setCategoryId(e.target.value)}
            >
              {categories
                .filter((c) => c.kind !== 'transfer')
                .map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
            </select>
          </label>
          <label className="field" style={{ minWidth: 145 }}>
            <span className="field-label">Member Attribution</span>
            <select
              className="select"
              value={memberVal}
              onChange={(e) => setMemberVal(e.target.value)}
            >
              <option value="ALL">Shared (Household)</option>
              {members.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
            </select>
          </label>
          <button type="submit" className="btn btn-primary">
            <Plus size={14} /> Add Rule
          </button>
        </form>

        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Rule / Pattern</th>
                <th>Type</th>
                <th>Behavior & Attribution</th>
                <th>Source</th>
                <th className="text-right">Status</th>
              </tr>
            </thead>
            <tbody>
              {memoryRules.map((rule) => {
                const cat = categories.find((c) => c.id === rule.categoryId);
                return (
                  <tr key={rule.id} style={{ opacity: rule.active ? 1 : 0.52 }}>
                    <td style={{ fontWeight: 600 }}>{rule.patternOrKey}</td>
                    <td>
                      <span className="badge badge-neutral">
                        {rule.ruleType.replace('_', ' ')}
                      </span>
                    </td>
                    <td>
                      <div>{rule.description}</div>
                      {(cat || rule.memberIds) && (
                        <div style={{ display: 'flex', gap: 6, marginTop: 4 }}>
                          {cat && <span className="badge badge-accent">{cat.name}</span>}
                          {rule.memberIds && (
                            <span className="badge badge-neutral">
                              {formatMemberAttribution(rule.memberIds, members)}
                            </span>
                          )}
                        </div>
                      )}
                    </td>
                    <td>
                      <span className="badge badge-positive">
                        {rule.source === 'user_override' ? 'Manual Override' : 'Confirmed'}
                      </span>
                    </td>
                    <td className="text-right">
                      <div style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
                        <button
                          type="button"
                          className="btn btn-sm"
                          aria-pressed={rule.active}
                          onClick={() => toggleMemoryRule(rule.id)}
                        >
                          {rule.active ? 'Active' : 'Paused'}
                        </button>
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          onClick={() => deleteMemoryRule(rule.id)}
                          aria-label={`Delete rule ${rule.patternOrKey}`}
                        >
                          <Trash2 size={14} />
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* Recorded One-Off Life Events */}
      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">One-Off Life Events</h2>
            <p className="card-subtitle">
              Major capital events linked to assets/liabilities and isolated from routine spending
              trends.
            </p>
          </div>
          <button type="button" className="btn btn-sm" onClick={onOpenLifeEvent}>
            <Plus size={14} /> Add Life Event
          </button>
        </div>

        <div className="queue-list">
          {lifeEvents.map((le) => (
            <div
              key={le.id}
              style={{
                padding: '13px 16px',
                borderRadius: 'var(--radius-md)',
                border: '1px solid var(--border-hairline)',
                background: 'var(--bg-canvas)',
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'flex-start',
                gap: 12,
                flexWrap: 'wrap',
              }}
            >
              <div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <Home size={15} color="var(--series-real)" />
                  <strong>{le.title}</strong>
                  <span className="badge badge-neutral">{le.eventDate}</span>
                </div>
                <p style={{ fontSize: 12.5, color: 'var(--ink-secondary)', marginTop: 4 }}>
                  {le.notes}
                </p>
              </div>
              <span className="badge badge-warning" style={{ textTransform: 'capitalize' }}>
                {le.eventType.replace('_', ' ')}
              </span>
            </div>
          ))}
        </div>
      </div>
    </>
  );
};
