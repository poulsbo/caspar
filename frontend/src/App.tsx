import React, { useState } from 'react';
import {
  LayoutDashboard,
  Landmark,
  ArrowLeftRight,
  Bell,
  BookOpen,
  Sliders,
  Upload,
  Plus,
  CheckCircle2,
} from 'lucide-react';
import { FinanceProvider, useFinance } from './state/FinanceContext';
import type { NavTab } from './types/finance';
import { formatMonthLabel } from './lib/analytics';
import { OverviewPage } from './pages/OverviewPage';
import { NetWorthPage } from './pages/NetWorthPage';
import { CashFlowPage } from './pages/CashFlowPage';
import { QueuePage } from './pages/QueuePage';
import { MemoryPage } from './pages/MemoryPage';
import { SettingsPage } from './pages/SettingsPage';
import { UploadStatementModal } from './components/UploadStatementModal';
import { AddLifeEventModal } from './components/AddLifeEventModal';

const NAV_ITEMS: { id: NavTab; label: string; icon: React.ReactNode }[] = [
  { id: 'overview', label: 'Overview', icon: <LayoutDashboard size={16} /> },
  { id: 'net-worth', label: 'Net Worth & Holdings', icon: <Landmark size={16} /> },
  { id: 'cash-flow', label: 'Cash Flow & Behavior', icon: <ArrowLeftRight size={16} /> },
  { id: 'queue', label: 'Confirmations & Anomalies', icon: <Bell size={16} /> },
  { id: 'memory', label: 'Household Memory', icon: <BookOpen size={16} /> },
  { id: 'settings', label: 'Models & Settings', icon: <Sliders size={16} /> },
];

const CasparShell: React.FC = () => {
  const {
    activeTab,
    setActiveTab,
    activeMonth,
    confirmations,
    config,
    members,
    toastMessage,
  } = useFinance();

  const [uploadOpen, setUploadOpen] = useState(false);
  const [lifeEventOpen, setLifeEventOpen] = useState(false);

  const pendingCount = confirmations.filter((c) => c.status === 'pending').length;
  const activeNav = NAV_ITEMS.find((n) => n.id === activeTab) ?? NAV_ITEMS[0];

  return (
    <div className="app-shell">
      <aside className="sidebar" aria-label="Primary navigation">
        <div className="brand">
          <div className="brand-mark">C</div>
          <div className="brand-text">
            <span className="brand-name">Caspar</span>
            <span className="brand-sub">Local · Phase 0 Mock-Up</span>
          </div>
        </div>

        <nav className="nav-list">
          {NAV_ITEMS.map((item) => (
            <button
              key={item.id}
              type="button"
              id={`nav-${item.id}`}
              className={`nav-item ${activeTab === item.id ? 'active' : ''}`}
              aria-current={activeTab === item.id ? 'page' : undefined}
              onClick={() => setActiveTab(item.id)}
            >
              <span className="nav-item-left">
                {item.icon}
                <span>{item.label}</span>
              </span>
              {item.id === 'queue' && pendingCount > 0 && (
                <span className="nav-badge">{pendingCount}</span>
              )}
            </button>
          ))}
        </nav>

        <div className="sidebar-footer">
          <div className="sidebar-meta-row">
            <span>Household</span>
            <span className="sidebar-meta-val">{members.length} members</span>
          </div>
          <div className="sidebar-meta-row">
            <span>Base Currency</span>
            <span className="sidebar-meta-val mono">{config.baseCurrency}</span>
          </div>
          <div className="sidebar-meta-row">
            <span>Categorizer</span>
            <span className="sidebar-meta-val mono" style={{ fontSize: 11 }}>
              {config.llm.stages.categorization.model}
            </span>
          </div>
        </div>
      </aside>

      <div className="main-column">
        <header className="topbar">
          <div className="topbar-left">
            <h1 className="page-title">{activeNav.label}</h1>
            <span className="period-pill">As of {formatMonthLabel(activeMonth)}</span>
            <select
              className="select mobile-nav-select"
              value={activeTab}
              onChange={(e) => setActiveTab(e.target.value as NavTab)}
              aria-label="Navigate pages"
            >
              {NAV_ITEMS.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.label}
                </option>
              ))}
            </select>
          </div>

          <div className="topbar-actions">
            <button
              type="button"
              id="btn-add-life-event"
              className="btn"
              onClick={() => setLifeEventOpen(true)}
            >
              <Plus size={14} /> One-Off Event
            </button>
            <button
              type="button"
              id="btn-upload-statement"
              className="btn btn-primary"
              onClick={() => setUploadOpen(true)}
            >
              <Upload size={14} /> Ingest Statement
            </button>
          </div>
        </header>

        <main className="content-wrap">
          {activeTab === 'overview' && <OverviewPage />}
          {activeTab === 'net-worth' && (
            <NetWorthPage onOpenLifeEvent={() => setLifeEventOpen(true)} />
          )}
          {activeTab === 'cash-flow' && <CashFlowPage />}
          {activeTab === 'queue' && <QueuePage />}
          {activeTab === 'memory' && (
            <MemoryPage onOpenLifeEvent={() => setLifeEventOpen(true)} />
          )}
          {activeTab === 'settings' && <SettingsPage />}
        </main>
      </div>

      <UploadStatementModal open={uploadOpen} onClose={() => setUploadOpen(false)} />
      <AddLifeEventModal open={lifeEventOpen} onClose={() => setLifeEventOpen(false)} />

      {toastMessage && (
        <div className="toast" role="status" aria-live="polite">
          <CheckCircle2 size={16} color="#6dd3a7" />
          <span>{toastMessage}</span>
        </div>
      )}
    </div>
  );
};

export default function App() {
  return (
    <FinanceProvider>
      <CasparShell />
    </FinanceProvider>
  );
}
