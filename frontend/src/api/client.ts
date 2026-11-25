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
  LifeEventType,
  LlmConfig,
  MemoryRule,
  Statement,
  Transaction,
} from '../types/finance';

export interface FinanceSnapshot {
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
}

export interface AddLifeEventInput {
  title: string;
  eventDate: string;
  eventType: LifeEventType;
  assetName?: string;
  assetValue?: number;
  loanName?: string;
  loanValue?: number;
  currency: CurrencyCode;
  notes: string;
  /** Optional UI fallback month (YYYY-MM) when eventDate is missing or invalid. */
  fallbackMonthKey?: string;
}

export interface ConfirmQueueItemOptions {
  categoryId?: string;
  memberIds?: string[] | 'ALL';
  markOneOff?: boolean;
  createRule?: boolean;
  note?: string;
}

export interface ItemOverrideUpdates {
  categoryId?: string;
  memberIds?: string[] | 'ALL';
  isOneOffException?: boolean;
}

export type AddMemoryRuleInput = Omit<MemoryRule, 'id' | 'updatedAt' | 'active'>;

export interface IngestResult {
  ingested: boolean;
  duplicate: boolean;
  confirmationId?: string;
  statementLabel: string;
  toast?: string;
  snapshot: FinanceSnapshot;
}

export interface RerunResult {
  reprocessed: number;
  model: string;
  snapshot: FinanceSnapshot;
}

export interface FinanceApiClient {
  getSnapshot(): FinanceSnapshot;
  confirmQueueItem(
    itemId: string,
    opts?: ConfirmQueueItemOptions,
  ): { snapshot: FinanceSnapshot; toast: string };
  dismissQueueItem(
    itemId: string,
    note?: string,
  ): { snapshot: FinanceSnapshot; toast: string };
  applyRuleOverride(
    merchant: string,
    categoryId: string,
    memberIds: string[] | 'ALL',
  ): { snapshot: FinanceSnapshot; updatedCount: number; toast: string };
  applyItemOverride(
    txId: string,
    updates: ItemOverrideUpdates,
  ): { snapshot: FinanceSnapshot; toast: string };
  ingestSimulatedStatement(sampleId: string, customFileName?: string): IngestResult;
  addLifeEvent(input: AddLifeEventInput): { snapshot: FinanceSnapshot; toast: string };
  toggleMemoryRule(id: string): { snapshot: FinanceSnapshot };
  deleteMemoryRule(id: string): { snapshot: FinanceSnapshot; toast: string };
  addMemoryRule(rule: AddMemoryRuleInput): {
    snapshot: FinanceSnapshot;
    toast: string;
  };
  updateBaseCurrency(currency: CurrencyCode): { snapshot: FinanceSnapshot; toast: string };
  updateFxRate(
    from: CurrencyCode,
    to: CurrencyCode,
    rate: number,
  ): {
    snapshot: FinanceSnapshot;
    toast: string;
  };
  updateLlmConfig(llm: LlmConfig): { snapshot: FinanceSnapshot; toast: string };
  rerunLatestBatchWithCurrentModel(overrideModel?: string): RerunResult;
}
