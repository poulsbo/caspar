import React, { createContext, useContext, useEffect, useRef, useState } from 'react';
import type {
  AddLifeEventInput,
  AddMemoryRuleInput,
  ConfirmQueueItemOptions,
  FinanceApiClient,
  FinanceSnapshot,
  IngestResult,
  ItemOverrideUpdates,
} from '../api/client';
import { MockApiClient } from '../api/mockApiClient';
import { MONTHS } from '../data/mockDataset';
import type {
  Account,
  AppConfig,
  BalanceSnapshot,
  Category,
  ConfirmationItem,
  CurrencyCode,
  FxRate,
  HoldingSnapshot,
  HouseholdMember,
  LifeEvent,
  LlmConfig,
  MemberFilter,
  MemoryRule,
  NavTab,
  Statement,
  Transaction,
} from '../types/finance';

export interface FinanceContextValue {
  config: AppConfig;
  members: HouseholdMember[];
  categories: Category[];
  accounts: Account[];
  balanceSnapshots: BalanceSnapshot[];
  holdings: HoldingSnapshot[];
  fxRates: FxRate[];
  statements: Statement[];
  transactions: Transaction[];
  lifeEvents: LifeEvent[];
  memoryRules: MemoryRule[];
  confirmations: ConfirmationItem[];
  months: string[];
  activeMonth: string;
  setActiveMonth: (m: string) => void;
  memberFilter: MemberFilter;
  setMemberFilter: (f: MemberFilter) => void;
  includeOneOffs: boolean;
  setIncludeOneOffs: (v: boolean) => void;
  activeTab: NavTab;
  setActiveTab: (t: NavTab) => void;
  toastMessage: string | null;
  showToast: (msg: string) => void;

  // Actions
  confirmQueueItem: (itemId: string, opts?: ConfirmQueueItemOptions) => void;
  dismissQueueItem: (itemId: string, note?: string) => void;
  applyRuleOverride: (
    merchant: string,
    categoryId: string,
    memberIds: string[] | 'ALL',
  ) => void;
  applyItemOverride: (txId: string, updates: ItemOverrideUpdates) => void;
  ingestSimulatedStatement: (sampleId: string, customFileName?: string) => IngestResult;
  addLifeEvent: (input: Omit<AddLifeEventInput, 'fallbackMonthKey'>) => void;
  toggleMemoryRule: (ruleId: string) => void;
  deleteMemoryRule: (ruleId: string) => void;
  addMemoryRule: (rule: AddMemoryRuleInput) => void;
  updateBaseCurrency: (currency: CurrencyCode) => void;
  updateFxRate: (fromCurrency: CurrencyCode, toCurrency: CurrencyCode, rate: number) => void;
  updateLlmConfig: (llm: LlmConfig) => void;
  rerunLatestBatchWithCurrentModel: (overrideModel?: string) => number;
}

export interface FinanceProviderProps {
  children: React.ReactNode;
  apiClient?: FinanceApiClient;
}

const FinanceContext = createContext<FinanceContextValue | null>(null);

export const FinanceProvider: React.FC<FinanceProviderProps> = ({
  children,
  apiClient,
}) => {
  const [defaultClient] = useState<FinanceApiClient>(() => new MockApiClient());
  const client = apiClient ?? defaultClient;

  const [trackedClient, setTrackedClient] = useState<FinanceApiClient>(client);
  const [snapshot, setSnapshot] = useState<FinanceSnapshot>(() => client.getSnapshot());

  if (trackedClient !== client) {
    setTrackedClient(client);
    setSnapshot(client.getSnapshot());
  }
  const [activeMonth, setActiveMonth] = useState<string>('2026-11');
  const [memberFilter, setMemberFilter] = useState<MemberFilter>('EVERYONE');
  const [includeOneOffs, setIncludeOneOffs] = useState<boolean>(false);
  const [activeTab, setActiveTab] = useState<NavTab>('overview');
  const [toastMessage, setToastMessage] = useState<string | null>(null);
  const toastTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (toastTimerRef.current !== null) {
        window.clearTimeout(toastTimerRef.current);
        toastTimerRef.current = null;
      }
    };
  }, []);

  const showToast = (msg: string) => {
    setToastMessage(msg);
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current);
    }
    toastTimerRef.current = window.setTimeout(() => {
      setToastMessage((curr) => (curr === msg ? null : curr));
      toastTimerRef.current = null;
    }, 3600);
  };

  const confirmQueueItem: FinanceContextValue['confirmQueueItem'] = (itemId, opts) => {
    const res = client.confirmQueueItem(itemId, opts);
    setSnapshot(res.snapshot);
    if (res.toast) showToast(res.toast);
  };

  const dismissQueueItem: FinanceContextValue['dismissQueueItem'] = (itemId, note) => {
    const res = client.dismissQueueItem(itemId, note);
    setSnapshot(res.snapshot);
    if (res.toast) showToast(res.toast);
  };

  const applyRuleOverride: FinanceContextValue['applyRuleOverride'] = (
    merchant,
    categoryId,
    memberIds,
  ) => {
    const res = client.applyRuleOverride(merchant, categoryId, memberIds);
    setSnapshot(res.snapshot);
    if (res.toast) showToast(res.toast);
  };

  const applyItemOverride: FinanceContextValue['applyItemOverride'] = (txId, updates) => {
    const res = client.applyItemOverride(txId, updates);
    setSnapshot(res.snapshot);
    if (res.toast) showToast(res.toast);
  };

  const ingestSimulatedStatement: FinanceContextValue['ingestSimulatedStatement'] = (
    sampleId,
    customFileName,
  ) => {
    const res = client.ingestSimulatedStatement(sampleId, customFileName);
    setSnapshot(res.snapshot);
    if (res.ingested) {
      setActiveMonth('2026-11');
    }
    if (res.toast) showToast(res.toast);
    return res;
  };

  const addLifeEvent: FinanceContextValue['addLifeEvent'] = (input) => {
    const res = client.addLifeEvent({ ...input, fallbackMonthKey: activeMonth });
    setSnapshot(res.snapshot);
    if (res.toast) showToast(res.toast);
  };

  const toggleMemoryRule: FinanceContextValue['toggleMemoryRule'] = (ruleId) => {
    const res = client.toggleMemoryRule(ruleId);
    setSnapshot(res.snapshot);
  };

  const deleteMemoryRule: FinanceContextValue['deleteMemoryRule'] = (ruleId) => {
    const res = client.deleteMemoryRule(ruleId);
    setSnapshot(res.snapshot);
    if (res.toast) showToast(res.toast);
  };

  const addMemoryRule: FinanceContextValue['addMemoryRule'] = (rule) => {
    const res = client.addMemoryRule(rule);
    setSnapshot(res.snapshot);
    if (res.toast) showToast(res.toast);
  };

  const updateBaseCurrency: FinanceContextValue['updateBaseCurrency'] = (currency) => {
    const res = client.updateBaseCurrency(currency);
    setSnapshot(res.snapshot);
    if (res.toast) showToast(res.toast);
  };

  const updateFxRate: FinanceContextValue['updateFxRate'] = (
    fromCurrency,
    toCurrency,
    rate,
  ) => {
    const res = client.updateFxRate(fromCurrency, toCurrency, rate);
    setSnapshot(res.snapshot);
    if (res.toast) showToast(res.toast);
  };

  const updateLlmConfig: FinanceContextValue['updateLlmConfig'] = (llm) => {
    const res = client.updateLlmConfig(llm);
    setSnapshot(res.snapshot);
    if (res.toast) showToast(res.toast);
  };

  const rerunLatestBatchWithCurrentModel: FinanceContextValue['rerunLatestBatchWithCurrentModel'] =
    (overrideModel) => {
      const res = client.rerunLatestBatchWithCurrentModel(overrideModel);
      setSnapshot(res.snapshot);
      showToast(
        `Re-ran ${res.reprocessed} AI-classified transactions with ${res.model}. All manual overrides preserved.`,
      );
      return res.reprocessed;
    };

  return (
    <FinanceContext.Provider
      value={{
        config: snapshot.config,
        members: snapshot.members,
        categories: snapshot.categories,
        accounts: snapshot.accounts,
        balanceSnapshots: snapshot.balanceSnapshots,
        holdings: snapshot.holdings,
        fxRates: snapshot.fxRates,
        statements: snapshot.statements,
        transactions: snapshot.transactions,
        lifeEvents: snapshot.lifeEvents,
        memoryRules: snapshot.memoryRules,
        confirmations: snapshot.confirmations,
        months: MONTHS,
        activeMonth,
        setActiveMonth,
        memberFilter,
        setMemberFilter,
        includeOneOffs,
        setIncludeOneOffs,
        activeTab,
        setActiveTab,
        toastMessage,
        showToast,
        confirmQueueItem,
        dismissQueueItem,
        applyRuleOverride,
        applyItemOverride,
        ingestSimulatedStatement,
        addLifeEvent,
        toggleMemoryRule,
        deleteMemoryRule,
        addMemoryRule,
        updateBaseCurrency,
        updateFxRate,
        updateLlmConfig,
        rerunLatestBatchWithCurrentModel,
      }}
    >
      {children}
    </FinanceContext.Provider>
  );
};

// oxlint-disable-next-line react/only-export-components
export function useFinance(): FinanceContextValue {
  const ctx = useContext(FinanceContext);
  if (!ctx) throw new Error('useFinance must be used inside FinanceProvider');
  return ctx;
}
