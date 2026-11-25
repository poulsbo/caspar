export type MemberRole = 'adult' | 'dependent';

export interface HouseholdMember {
  id: string;
  name: string;
  role: MemberRole;
  accentColor: string;
}

export type AccountType =
  | 'checking'
  | 'savings'
  | 'credit_card'
  | 'brokerage'
  | 'retirement'
  | 'real_asset'
  | 'loan';

export type CurrencyCode = 'USD' | 'EUR' | 'GBP' | 'CAD';

export interface AccountOwnership {
  memberId: string;
  sharePct: number; // 0..100
}

export interface Account {
  id: string;
  name: string;
  institution: string;
  type: AccountType;
  subtype?: string;
  currency: CurrencyCode;
  defaultMemberId: string | null; // null => Shared / Joint
  ownership: AccountOwnership[];
  cardHints?: Record<string, string>; // last4 -> memberId
  lifeEventId?: string;
  lastValuationNote?: string;
}

export type ReconciliationStatus = 'verified' | 'mismatch' | 'manual';

export interface Statement {
  id: string;
  accountId: string;
  fileName: string;
  fileHash?: string; // SHA/fingerprint for duplicate upload protection
  sampleId?: string; // Phase 0 simulated sample identifier
  periodStart: string; // YYYY-MM-DD
  periodEnd: string; // YYYY-MM-DD
  currency: CurrencyCode;
  openingBalance: number;
  closingBalance: number;
  reconciliationStatus: ReconciliationStatus;
  reconciliationDelta: number;
  llmProvider: string;
  llmModel: string;
  uploadedAt: string;
}

export interface BalanceSnapshot {
  id: string;
  accountId: string;
  statementId?: string;
  asOfDate: string; // YYYY-MM-DD
  monthKey: string; // YYYY-MM
  balance: number; // signed in native currency (+ asset, - liability)
  currency: CurrencyCode;
  source: 'statement' | 'manual' | 'life_event';
}

export type AssetClass = 'etf' | 'equity' | 'mutual_fund' | 'bond' | 'cash' | 'other';

export interface HoldingSnapshot {
  id: string;
  accountId: string;
  asOfDate: string;
  symbol: string;
  name: string;
  assetClass: AssetClass;
  quantity: number;
  unitPrice: number;
  marketValue: number;
  currency: CurrencyCode;
}

export interface FxRate {
  fromCurrency: CurrencyCode;
  toCurrency: CurrencyCode;
  rateDate: string;
  rate: number; // 1 fromCurrency = rate * toCurrency
  source: 'auto' | 'statement' | 'manual';
}

export type CategoryKind = 'income' | 'expense' | 'savings_investment' | 'transfer';

export interface Category {
  id: string;
  name: string;
  kind: CategoryKind;
  isSystemDefault: boolean;
}

export interface Transaction {
  id: string;
  accountId: string;
  statementId?: string;
  postedDate: string; // YYYY-MM-DD
  monthKey: string; // YYYY-MM
  amount: number; // signed native amount: + inflow, - outflow
  currency: CurrencyCode;
  settledBaseAmount?: number; // exact USD/base amount if foreign charge settled on card
  rawDescription: string;
  normalizedMerchant: string;
  cardMemberHint?: string; // e.g. '4421'
  aiCategoryId: string;
  overrideCategoryId?: string | null;
  aiMemberIds: string[] | 'ALL';
  overrideMemberIds?: string[] | 'ALL' | null;
  aiConfidence: number;
  aiModel: string;
  isInternalTransfer: boolean;
  transferPairId?: string;
  lifeEventId?: string;
  isOneOffException: boolean;
}

export type LifeEventType = 'home_purchase' | 'vehicle' | 'windfall' | 'renovation' | 'other';

export interface LifeEvent {
  id: string;
  title: string;
  eventDate: string;
  eventType: LifeEventType;
  notes: string;
  metadata: Record<string, string | number>;
}

export type MemoryRuleType =
  | 'merchant_map'
  | 'recurring_series'
  | 'account_default'
  | 'member_hint'
  | 'general_fact';

export interface MemoryRule {
  id: string;
  ruleType: MemoryRuleType;
  patternOrKey: string;
  description: string;
  categoryId?: string;
  memberIds?: string[] | 'ALL';
  expectedBand?: [number, number];
  cadence?: 'monthly' | 'biweekly' | 'annual';
  source: 'user_confirmed' | 'user_override';
  active: boolean;
  updatedAt: string;
}

export type ConfirmationItemType =
  | 'new_pattern'
  | 'low_confidence'
  | 'trend_anomaly'
  | 'suspicious_txn'
  | 'reconciliation_issue';

export type ConfirmationStatus = 'pending' | 'confirmed' | 'dismissed' | 'edited';

export interface ConfirmationItem {
  id: string;
  itemType: ConfirmationItemType;
  status: ConfirmationStatus;
  title: string;
  summaryPrompt: string;
  rationale: string;
  severity: 'info' | 'attention' | 'alert';
  proposedCategoryId?: string;
  proposedMemberIds?: string[] | 'ALL';
  proposedMerchantPattern?: string;
  proposedRecurringBand?: [number, number];
  proposedMarkOneOff?: boolean;
  evidenceTransactionIds: string[];
  categoryPeriod?: { categoryId: string; monthKey: string };
  createdAt: string;
  resolvedNote?: string;
}

export interface LlmModelSpec {
  provider: 'anthropic' | 'gemini' | 'openai' | 'openrouter' | 'ollama';
  model: string;
  baseUrl?: string;
}

export interface LlmConfig {
  defaultModel: LlmModelSpec;
  stages: {
    pdfExtraction: LlmModelSpec;
    categorization: LlmModelSpec;
    anomalyReview: LlmModelSpec;
  };
}

export interface AppConfig {
  householdName: string;
  baseCurrency: CurrencyCode;
  llm: LlmConfig;
}

export type MemberFilter = 'EVERYONE' | 'SHARED' | string; // memberId

export type NavTab =
  | 'overview'
  | 'net-worth'
  | 'cash-flow'
  | 'queue'
  | 'memory'
  | 'settings';
