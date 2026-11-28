import React from 'react';
import { useFinance } from '../state/FinanceContext';
import type { MemberFilter } from '../types/finance';

interface Props {
  value: MemberFilter;
  onChange: (filter: MemberFilter) => void;
  includeShared?: boolean;
}

export const MemberFilterBar: React.FC<Props> = ({
  value,
  onChange,
  includeShared = true,
}) => {
  const { members } = useFinance();

  return (
    <div className="segmented" role="tablist" aria-label="Filter by household member">
      <button
        type="button"
        role="tab"
        aria-selected={value === 'EVERYONE'}
        className={`segmented-btn ${value === 'EVERYONE' ? 'active' : ''}`}
        onClick={() => onChange('EVERYONE')}
      >
        Everyone
      </button>
      {includeShared && (
        <button
          type="button"
          role="tab"
          aria-selected={value === 'SHARED'}
          className={`segmented-btn ${value === 'SHARED' ? 'active' : ''}`}
          onClick={() => onChange('SHARED')}
        >
          Shared
        </button>
      )}
      {members.map((m) => (
        <button
          key={m.id}
          type="button"
          role="tab"
          aria-selected={value === m.id}
          className={`segmented-btn ${value === m.id ? 'active' : ''}`}
          onClick={() => onChange(m.id)}
        >
          <span className="member-dot" style={{ backgroundColor: m.accentColor }} />
          {m.name}
        </button>
      ))}
    </div>
  );
};
