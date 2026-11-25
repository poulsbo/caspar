import {
  INITIAL_ACCOUNTS,
  INITIAL_BALANCE_SNAPSHOTS,
  INITIAL_CATEGORIES,
  INITIAL_CONFIG,
  INITIAL_CONFIRMATIONS,
  INITIAL_FX_RATES,
  INITIAL_HOLDINGS,
  INITIAL_LIFE_EVENTS,
  INITIAL_MEMBERS,
  INITIAL_MEMORY_RULES,
  INITIAL_STATEMENTS,
  INITIAL_TRANSACTIONS,
  MONTHS,
  SIMULATED_STATEMENTS,
} from '../data/mockDataset';
import type {
  Account,
  AccountOwnership,
  BalanceSnapshot,
  ConfirmationItem,
  CurrencyCode,
  FxRate,
  LifeEvent,
  LlmConfig,
  MemoryRule,
  Statement,
  Transaction,
} from '../types/finance';
import type {
  AddLifeEventInput,
  AddMemoryRuleInput,
  ConfirmQueueItemOptions,
  FinanceApiClient,
  FinanceSnapshot,
  IngestResult,
  ItemOverrideUpdates,
  RerunResult,
} from './client';

const MONTH_KEY_RE = /^\d{4}-(0[1-9]|1[0-2])$/;
const ISO_DATE_RE = /^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$/;
const TRAILING_NUM_RE = /-(\d+)$/;
const MAX_SEED_SEQ_JUMP = 1_000_000_000;

export const MIN_FX_RATE = 1e-6;
export const MAX_FX_RATE = 1e6;
export const MAX_LIFE_EVENT_VALUATION = 1_000_000_000_000;

function isValidIsoCalendarDate(value: string): boolean {
  if (!ISO_DATE_RE.test(value)) return false;
  const [yStr, mStr, dStr] = value.split('-');
  const y = Number(yStr);
  const m = Number(mStr);
  const d = Number(dStr);
  const dt = new Date(Date.UTC(y, m - 1, d));
  return (
    dt.getUTCFullYear() === y &&
    dt.getUTCMonth() === m - 1 &&
    dt.getUTCDate() === d
  );
}

function cloneDeep<T>(value: T): T {
  return structuredClone(value);
}

function cloneMemberIds(memberIds: string[] | 'ALL'): string[] | 'ALL' {
  return memberIds === 'ALL' ? 'ALL' : [...memberIds];
}

function memberIdsEqual(
  a?: string[] | 'ALL' | null,
  b?: string[] | 'ALL' | null,
): boolean {
  if (a === b) return true;
  if (!a || !b || a === 'ALL' || b === 'ALL') return false;
  if (a.length !== b.length) return false;
  const sortedA = [...a].sort();
  const sortedB = [...b].sort();
  return sortedA.every((val, idx) => val === sortedB[idx]);
}

function createSeedSnapshot(): FinanceSnapshot {
  return cloneDeep({
    config: INITIAL_CONFIG,
    members: INITIAL_MEMBERS,
    categories: INITIAL_CATEGORIES,
    accounts: INITIAL_ACCOUNTS,
    balanceSnapshots: INITIAL_BALANCE_SNAPSHOTS,
    holdings: INITIAL_HOLDINGS,
    fxRates: INITIAL_FX_RATES,
    statements: INITIAL_STATEMENTS,
    transactions: INITIAL_TRANSACTIONS,
    lifeEvents: INITIAL_LIFE_EVENTS,
    memoryRules: INITIAL_MEMORY_RULES,
    confirmations: INITIAL_CONFIRMATIONS,
  });
}

function upsertFxPair(rates: FxRate[], entry: FxRate): FxRate[] {
  const idx = rates.findIndex(
    (r) => r.fromCurrency === entry.fromCurrency && r.toCurrency === entry.toCurrency,
  );
  if (idx >= 0) {
    const copy = [...rates];
    copy[idx] = entry;
    return copy;
  }
  return [...rates, entry];
}

function collectAllEntityIds(state: FinanceSnapshot): Set<string> {
  const ids = new Set<string>();
  for (const m of state.members) ids.add(m.id);
  for (const a of state.accounts) ids.add(a.id);
  for (const c of state.categories) ids.add(c.id);
  for (const b of state.balanceSnapshots) ids.add(b.id);
  for (const h of state.holdings) ids.add(h.id);
  for (const s of state.statements) ids.add(s.id);
  for (const t of state.transactions) ids.add(t.id);
  for (const l of state.lifeEvents) ids.add(l.id);
  for (const r of state.memoryRules) ids.add(r.id);
  for (const c of state.confirmations) ids.add(c.id);
  return ids;
}

function computeInitialIdSeq(ids: Iterable<string>): number {
  let maxSuffix = 0;
  for (const id of ids) {
    const match = TRAILING_NUM_RE.exec(id);
    if (!match) continue;
    const n = Number(match[1]);
    if (Number.isSafeInteger(n) && n > maxSuffix && n <= MAX_SEED_SEQ_JUMP) {
      maxSuffix = n;
    }
  }
  return maxSuffix + 1;
}

export class MockApiClient implements FinanceApiClient {
  private state: FinanceSnapshot;
  private idSeq: number;
  private usedIds: Set<string>;

  constructor(seed?: Partial<FinanceSnapshot>) {
    const defaults = createSeedSnapshot();
    this.state = seed ? cloneDeep({ ...defaults, ...seed }) : defaults;
    this.usedIds = collectAllEntityIds(this.state);
    this.idSeq = computeInitialIdSeq(this.usedIds);
  }

  private hasExistingId(id: string): boolean {
    return (
      this.state.members.some((m) => m.id === id) ||
      this.state.accounts.some((a) => a.id === id) ||
      this.state.categories.some((c) => c.id === id) ||
      this.state.balanceSnapshots.some((b) => b.id === id) ||
      this.state.holdings.some((h) => h.id === id) ||
      this.state.statements.some((s) => s.id === id) ||
      this.state.transactions.some((t) => t.id === id) ||
      this.state.lifeEvents.some((l) => l.id === id) ||
      this.state.memoryRules.some((r) => r.id === id) ||
      this.state.confirmations.some((c) => c.id === id)
    );
  }

  private nextId(prefix: string): string {
    let candidate = `${prefix}-${this.idSeq++}`;
    while (this.usedIds.has(candidate) || this.hasExistingId(candidate)) {
      candidate = `${prefix}-${this.idSeq++}`;
    }
    this.usedIds.add(candidate);
    return candidate;
  }

  private reserveId(preferredId: string): string {
    if (!this.usedIds.has(preferredId) && !this.hasExistingId(preferredId)) {
      this.usedIds.add(preferredId);
      return preferredId;
    }
    return this.nextId(preferredId);
  }

  private getJointAdultOwnership(): AccountOwnership[] {
    const adults = this.state.members.filter((m) => m.role === 'adult');
    if (adults.length === 0) {
      return [
        { memberId: 'm-alex', sharePct: 50 },
        { memberId: 'm-jordan', sharePct: 50 },
      ];
    }
    const baseShare = Math.floor(100 / adults.length);
    const remainder = 100 - baseShare * adults.length;
    return adults.map((member, idx) => ({
      memberId: member.id,
      sharePct: idx === 0 ? baseShare + remainder : baseShare,
    }));
  }

  getSnapshot(): FinanceSnapshot {
    return cloneDeep(this.state);
  }

  confirmQueueItem(
    itemId: string,
    opts?: ConfirmQueueItemOptions,
  ): { snapshot: FinanceSnapshot; toast: string } {
    const item = this.state.confirmations.find((c) => c.id === itemId);
    if (!item) {
      return { snapshot: this.getSnapshot(), toast: '' };
    }

    const targetCategoryId = opts?.categoryId ?? item.proposedCategoryId;
    const targetMemberIds = opts?.memberIds ?? item.proposedMemberIds;
    const markOneOff = opts?.markOneOff ?? Boolean(item.proposedMarkOneOff);
    const shouldCreateRule = opts?.createRule !== false;

    if (item.evidenceTransactionIds.length > 0) {
      this.state.transactions = this.state.transactions.map((tx) => {
        if (!item.evidenceTransactionIds.includes(tx.id)) return tx;
        return {
          ...tx,
          overrideCategoryId:
            targetCategoryId !== undefined ? targetCategoryId : tx.overrideCategoryId,
          overrideMemberIds:
            targetMemberIds !== undefined
              ? cloneMemberIds(targetMemberIds)
              : tx.overrideMemberIds,
          isOneOffException: markOneOff ? true : tx.isOneOffException,
        };
      });
    }

    if (shouldCreateRule) {
      if (item.proposedMerchantPattern && !markOneOff) {
        const catName =
          this.state.categories.find((c) => c.id === targetCategoryId)?.name ??
          'Selected category';
        const memLabel =
          targetMemberIds === 'ALL'
            ? 'Shared'
            : (targetMemberIds ?? [])
                .map((id) => this.state.members.find((m) => m.id === id)?.name)
                .filter(Boolean)
                .join(' & ') || 'Shared';

        const pattern = item.proposedMerchantPattern;
        const newRule: MemoryRule = {
          id: this.nextId('mr'),
          ruleType: item.proposedRecurringBand ? 'recurring_series' : 'merchant_map',
          patternOrKey: pattern,
          description: item.proposedRecurringBand
            ? `Recurring ${pattern} → ${catName} (${memLabel}), expected $${item.proposedRecurringBand[0]}–$${item.proposedRecurringBand[1]}/mo.`
            : `Classify ${pattern} as ${catName} (${memLabel}).`,
          categoryId: targetCategoryId,
          memberIds:
            targetMemberIds !== undefined ? cloneMemberIds(targetMemberIds) : undefined,
          expectedBand: item.proposedRecurringBand
            ? ([...item.proposedRecurringBand] as [number, number])
            : undefined,
          cadence: item.proposedRecurringBand ? 'monthly' : undefined,
          source:
            opts?.categoryId !== undefined || opts?.memberIds !== undefined
              ? 'user_override'
              : 'user_confirmed',
          active: true,
          updatedAt: '2026-11-24',
        };

        const filtered = this.state.memoryRules.filter(
          (r) => r.patternOrKey.toLowerCase() !== pattern.toLowerCase(),
        );
        this.state.memoryRules = [newRule, ...filtered];
      } else if (markOneOff) {
        const patternKey = `One-Off: ${item.title}`;
        const newRule: MemoryRule = {
          id: this.nextId('mr'),
          ruleType: 'general_fact',
          patternOrKey: patternKey,
          description:
            opts?.note ??
            'Marked as One-Off exception so normal monthly spending baselines stay unaffected.',
          source: 'user_override',
          active: true,
          updatedAt: '2026-11-24',
        };
        const filtered = this.state.memoryRules.filter(
          (r) => r.patternOrKey.toLowerCase() !== patternKey.toLowerCase(),
        );
        this.state.memoryRules = [newRule, ...filtered];
      }
    }

    const isEdited =
      (opts?.categoryId !== undefined && opts.categoryId !== item.proposedCategoryId) ||
      (opts?.memberIds !== undefined &&
        !memberIdsEqual(opts.memberIds, item.proposedMemberIds));

    this.state.confirmations = this.state.confirmations.map((c) =>
      c.id === itemId
        ? {
            ...c,
            status: isEdited ? 'edited' : 'confirmed',
            resolvedNote:
              opts?.note ??
              (markOneOff
                ? 'Marked as One-Off exception and excluded from monthly baseline.'
                : shouldCreateRule && item.proposedMerchantPattern
                  ? `Confirmed and saved "${item.proposedMerchantPattern}" to Household Memory.`
                  : 'Confirmed and baseline acknowledged.'),
          }
        : c,
    );

    const toast = markOneOff
      ? 'Marked as One-Off — excluded from monthly spending baseline.'
      : shouldCreateRule && item.proposedMerchantPattern
        ? `Saved "${item.proposedMerchantPattern}" to Household Memory.`
        : 'Confirmation recorded.';

    return { snapshot: this.getSnapshot(), toast };
  }

  dismissQueueItem(
    itemId: string,
    note?: string,
  ): { snapshot: FinanceSnapshot; toast: string } {
    const item = this.state.confirmations.find((c) => c.id === itemId);
    if (!item) {
      return { snapshot: this.getSnapshot(), toast: '' };
    }

    this.state.confirmations = this.state.confirmations.map((c) =>
      c.id === itemId
        ? {
            ...c,
            status: 'dismissed',
            resolvedNote: note ?? 'Dismissed as expected.',
          }
        : c,
    );

    return {
      snapshot: this.getSnapshot(),
      toast: note ?? 'Item dismissed.',
    };
  }

  applyRuleOverride(
    merchant: string,
    categoryId: string,
    memberIds: string[] | 'ALL',
  ): { snapshot: FinanceSnapshot; updatedCount: number; toast: string } {
    const normalizedTarget = merchant.toLowerCase();
    let updatedCount = 0;

    this.state.transactions = this.state.transactions.map((tx) => {
      if (tx.normalizedMerchant.toLowerCase() !== normalizedTarget) return tx;
      updatedCount += 1;
      return {
        ...tx,
        overrideCategoryId: categoryId,
        overrideMemberIds: cloneMemberIds(memberIds),
      };
    });

    const catName =
      this.state.categories.find((c) => c.id === categoryId)?.name ?? 'Category';
    const memLabel =
      memberIds === 'ALL'
        ? 'Shared'
        : memberIds
            .map((id) => this.state.members.find((m) => m.id === id)?.name)
            .filter(Boolean)
            .join(' & ');

    const filtered = this.state.memoryRules.filter(
      (r) => r.patternOrKey.toLowerCase() !== normalizedTarget,
    );

    this.state.memoryRules = [
      {
        id: this.nextId('mr'),
        ruleType: 'merchant_map',
        patternOrKey: merchant,
        description: `Manual rule: always classify ${merchant} as ${catName} (${memLabel}).`,
        categoryId,
        memberIds: cloneMemberIds(memberIds),
        source: 'user_override',
        active: true,
        updatedAt: '2026-11-24',
      },
      ...filtered,
    ];

    return {
      snapshot: this.getSnapshot(),
      updatedCount,
      toast: `Updated all "${merchant}" items and saved rule to Household Memory.`,
    };
  }

  applyItemOverride(
    txId: string,
    updates: ItemOverrideUpdates,
  ): { snapshot: FinanceSnapshot; toast: string } {
    this.state.transactions = this.state.transactions.map((tx) => {
      if (tx.id !== txId) return tx;
      return {
        ...tx,
        overrideCategoryId:
          updates.categoryId !== undefined ? updates.categoryId : tx.overrideCategoryId,
        overrideMemberIds:
          updates.memberIds !== undefined
            ? cloneMemberIds(updates.memberIds)
            : tx.overrideMemberIds,
        isOneOffException:
          updates.isOneOffException !== undefined
            ? updates.isOneOffException
            : tx.isOneOffException,
      };
    });

    return {
      snapshot: this.getSnapshot(),
      toast: 'Single-item override saved (Household Memory unchanged).',
    };
  }

  ingestSimulatedStatement(sampleId: string, customFileName?: string): IngestResult {
    const sample = SIMULATED_STATEMENTS.find((s) => s.id === sampleId);
    if (!sample) {
      return {
        ingested: false,
        duplicate: false,
        statementLabel: sampleId,
        toast: `Unknown statement sample "${sampleId}".`,
        snapshot: this.getSnapshot(),
      };
    }
    const resolvedFileName = customFileName?.trim() || sample.fileName;
    const normalizedFileName = resolvedFileName.toLowerCase();
    const fileHash = `sha256:sim:${sample.id}`;

    const isDuplicate = this.state.statements.some(
      (s) =>
        s.sampleId === sample.id ||
        s.fileHash === fileHash ||
        s.fileName.toLowerCase() === normalizedFileName,
    );

    if (isDuplicate) {
      return {
        ingested: false,
        duplicate: true,
        statementLabel: sample.label,
        toast: `Duplicate statement skipped — "${resolvedFileName}" was already ingested.`,
        snapshot: this.getSnapshot(),
      };
    }

    const acc = this.state.accounts.find((a) => a.id === sample.accountId);
    if (!acc) {
      return {
        ingested: false,
        duplicate: false,
        statementLabel: sample.label,
        toast: 'Target account not found.',
        snapshot: this.getSnapshot(),
      };
    }

    const stmtId = this.nextId('stmt-sim');
    const latestBalance =
      this.state.balanceSnapshots
        .filter((b) => b.accountId === acc.id)
        .sort((a, b) => b.monthKey.localeCompare(a.monthKey))[0]?.balance ?? 0;

    const newStmt: Statement = {
      id: stmtId,
      accountId: acc.id,
      fileName: resolvedFileName,
      fileHash,
      sampleId: sample.id,
      periodStart: '2026-11-24',
      periodEnd: '2026-11-24',
      currency: acc.currency,
      openingBalance: latestBalance,
      closingBalance: sample.newBalance,
      reconciliationStatus: 'verified',
      reconciliationDelta: 0,
      llmProvider:
        sample.format === 'CSV'
          ? 'deterministic'
          : this.state.config.llm.stages.pdfExtraction.provider,
      llmModel:
        sample.format === 'CSV'
          ? 'csv-parser'
          : this.state.config.llm.stages.pdfExtraction.model,
      uploadedAt: new Date().toISOString(),
    };

    const newTxIds: string[] = [];
    const newTxns: Transaction[] = sample.transactions.map((t) => {
      const id = this.nextId('tx-sim');
      newTxIds.push(id);
      return {
        ...t,
        id,
        statementId: stmtId,
        aiMemberIds: cloneMemberIds(t.aiMemberIds),
        overrideMemberIds:
          t.overrideMemberIds !== undefined && t.overrideMemberIds !== null
            ? cloneMemberIds(t.overrideMemberIds)
            : t.overrideMemberIds,
        aiModel:
          t.aiModel === 'deterministic-rule'
            ? 'deterministic-rule'
            : this.state.config.llm.stages.categorization.model,
      };
    });

    this.state.statements = [newStmt, ...this.state.statements];
    this.state.transactions = [...newTxns, ...this.state.transactions];

    const snapIdx = this.state.balanceSnapshots.findIndex(
      (b) => b.accountId === acc.id && b.monthKey === '2026-11',
    );
    if (snapIdx >= 0) {
      const copy = [...this.state.balanceSnapshots];
      copy[snapIdx] = {
        ...copy[snapIdx],
        balance: sample.newBalance,
        statementId: stmtId,
      };
      this.state.balanceSnapshots = copy;
    } else {
      this.state.balanceSnapshots = [
        ...this.state.balanceSnapshots,
        {
          id: this.nextId(`bs-${acc.id}-2026-11`),
          accountId: acc.id,
          statementId: stmtId,
          asOfDate: '2026-11-24',
          monthKey: '2026-11',
          balance: sample.newBalance,
          currency: acc.currency,
          source: 'statement',
        },
      ];
    }

    if (sample.holdingUpdates && sample.holdingUpdates.length > 0) {
      const updates = sample.holdingUpdates;
      this.state.holdings = this.state.holdings.map((h) => {
        const upd = updates.find(
          (u) => u.accountId === h.accountId && u.symbol === h.symbol,
        );
        if (!upd) return h;
        const nextQty = h.quantity + upd.deltaQty;
        return {
          ...h,
          quantity: nextQty,
          marketValue: Math.round(nextQty * upd.unitPrice),
          asOfDate: '2026-11-24',
        };
      });
    }

    const newConf: ConfirmationItem = {
      ...sample.newConfirmation,
      id: this.nextId('conf-sim'),
      proposedMemberIds:
        sample.newConfirmation.proposedMemberIds !== undefined
          ? cloneMemberIds(sample.newConfirmation.proposedMemberIds)
          : undefined,
      proposedRecurringBand: sample.newConfirmation.proposedRecurringBand
        ? ([...sample.newConfirmation.proposedRecurringBand] as [number, number])
        : undefined,
      evidenceTransactionIds: newTxIds.slice(0, 1),
      createdAt: new Date().toISOString(),
    };
    this.state.confirmations = [newConf, ...this.state.confirmations];

    return {
      ingested: true,
      duplicate: false,
      confirmationId: newConf.id,
      statementLabel: sample.label,
      toast: `Ingested ${newStmt.fileName} — reconciled ($0.00 delta) & added 1 confirmation.`,
      snapshot: this.getSnapshot(),
    };
  }

  addLifeEvent(input: AddLifeEventInput): { snapshot: FinanceSnapshot; toast: string } {
    const rawEventDate = typeof input.eventDate === 'string' ? input.eventDate : '';
    let eventMonthKey: string;
    let asOfDate: string;

    if (isValidIsoCalendarDate(rawEventDate)) {
      eventMonthKey = rawEventDate.slice(0, 7);
      asOfDate = rawEventDate;
    } else if (MONTH_KEY_RE.test(rawEventDate)) {
      eventMonthKey = rawEventDate;
      asOfDate = `${eventMonthKey}-01`;
    } else {
      eventMonthKey =
        input.fallbackMonthKey && MONTH_KEY_RE.test(input.fallbackMonthKey)
          ? input.fallbackMonthKey
          : MONTHS[MONTHS.length - 1];
      asOfDate = `${eventMonthKey}-01`;
    }

    if (
      (typeof input.assetValue === 'number' &&
        Number.isFinite(input.assetValue) &&
        input.assetValue > MAX_LIFE_EVENT_VALUATION) ||
      (typeof input.loanValue === 'number' &&
        Number.isFinite(input.loanValue) &&
        Math.abs(input.loanValue) > MAX_LIFE_EVENT_VALUATION)
    ) {
      return {
        snapshot: this.getSnapshot(),
        toast: 'Asset and loan valuations must not exceed 1,000,000,000,000.',
      };
    }

    const validAssetValue =
      typeof input.assetValue === 'number' &&
      Number.isFinite(input.assetValue) &&
      input.assetValue > 0 &&
      input.assetValue <= MAX_LIFE_EVENT_VALUATION
        ? input.assetValue
        : undefined;
    const validLoanValue =
      typeof input.loanValue === 'number' &&
      Number.isFinite(input.loanValue) &&
      input.loanValue !== 0 &&
      Math.abs(input.loanValue) <= MAX_LIFE_EVENT_VALUATION
        ? Math.abs(input.loanValue)
        : undefined;

    const leId = this.nextId('le');
    const newEvent: LifeEvent = {
      id: leId,
      title: input.title,
      eventDate: asOfDate,
      eventType: input.eventType,
      notes: input.notes,
      metadata: {
        ...(validAssetValue !== undefined ? { assetValue: validAssetValue } : {}),
        ...(validLoanValue !== undefined ? { loanValue: validLoanValue } : {}),
      },
    };
    this.state.lifeEvents = [newEvent, ...this.state.lifeEvents];

    const newAccounts: Account[] = [];
    const newSnapshots: BalanceSnapshot[] = [];
    const ownership = this.getJointAdultOwnership();

    const trimmedAssetName = input.assetName?.trim();
    if (trimmedAssetName && validAssetValue !== undefined) {
      const accId = this.nextId('acc-asset');
      newAccounts.push({
        id: accId,
        name: trimmedAssetName,
        institution: 'One-Off Asset',
        type: 'real_asset',
        subtype: input.eventType.replace('_', ' '),
        currency: input.currency,
        defaultMemberId: null,
        ownership: cloneDeep(ownership),
        lifeEventId: leId,
        lastValuationNote: `Added via Life Event (${asOfDate})`,
      });
      newSnapshots.push({
        id: this.reserveId(`bs-${accId}-${eventMonthKey}`),
        accountId: accId,
        asOfDate,
        monthKey: eventMonthKey,
        balance: validAssetValue,
        currency: input.currency,
        source: 'life_event',
      });
    }

    const trimmedLoanName = input.loanName?.trim();
    if (trimmedLoanName && validLoanValue !== undefined) {
      const loanId = this.nextId('acc-loan');
      newAccounts.push({
        id: loanId,
        name: trimmedLoanName,
        institution: 'One-Off Liability',
        type: 'loan',
        subtype: 'Linked Loan',
        currency: input.currency,
        defaultMemberId: null,
        ownership: cloneDeep(ownership),
        lifeEventId: leId,
      });
      newSnapshots.push({
        id: this.reserveId(`bs-${loanId}-${eventMonthKey}`),
        accountId: loanId,
        asOfDate,
        monthKey: eventMonthKey,
        balance: -validLoanValue,
        currency: input.currency,
        source: 'life_event',
      });
    }

    if (newAccounts.length > 0) {
      this.state.accounts = [...this.state.accounts, ...newAccounts];
      this.state.balanceSnapshots = [...this.state.balanceSnapshots, ...newSnapshots];
    }

    this.state.memoryRules = [
      {
        id: this.nextId('mr-le'),
        ruleType: 'general_fact',
        patternOrKey: input.title,
        description: `One-off event (${asOfDate}): ${input.notes || input.title}`,
        source: 'user_confirmed',
        active: true,
        updatedAt: '2026-11-24',
      },
      ...this.state.memoryRules,
    ];

    return {
      snapshot: this.getSnapshot(),
      toast: `Recorded "${input.title}" and updated Net Worth.`,
    };
  }

  toggleMemoryRule(id: string): { snapshot: FinanceSnapshot } {
    this.state.memoryRules = this.state.memoryRules.map((r) =>
      r.id === id ? { ...r, active: !r.active } : r,
    );
    return { snapshot: this.getSnapshot() };
  }

  deleteMemoryRule(id: string): { snapshot: FinanceSnapshot; toast: string } {
    this.state.memoryRules = this.state.memoryRules.filter((r) => r.id !== id);
    return {
      snapshot: this.getSnapshot(),
      toast: 'Removed rule from Household Memory.',
    };
  }

  addMemoryRule(rule: AddMemoryRuleInput): { snapshot: FinanceSnapshot; toast: string } {
    const trimmedKey = rule.patternOrKey.trim();
    const normalizedKey = trimmedKey.toLowerCase();
    const existingIdx = this.state.memoryRules.findIndex(
      (r) => r.patternOrKey.trim().toLowerCase() === normalizedKey,
    );

    if (existingIdx >= 0) {
      const existing = this.state.memoryRules[existingIdx];
      const updatedRule: MemoryRule = {
        ...cloneDeep(rule),
        patternOrKey: trimmedKey,
        id: existing.id,
        active: true,
        updatedAt: '2026-11-24',
      };
      this.state.memoryRules = [
        updatedRule,
        ...this.state.memoryRules.filter((_, idx) => idx !== existingIdx),
      ];
      return {
        snapshot: this.getSnapshot(),
        toast: `Updated "${trimmedKey}" in Household Memory.`,
      };
    }

    const newRule: MemoryRule = {
      ...cloneDeep(rule),
      patternOrKey: trimmedKey,
      id: this.nextId('mr'),
      active: true,
      updatedAt: '2026-11-24',
    };
    this.state.memoryRules = [newRule, ...this.state.memoryRules];
    return {
      snapshot: this.getSnapshot(),
      toast: `Added "${trimmedKey}" to Household Memory.`,
    };
  }

  updateBaseCurrency(currency: CurrencyCode): { snapshot: FinanceSnapshot; toast: string } {
    this.state.config = { ...this.state.config, baseCurrency: currency };
    return {
      snapshot: this.getSnapshot(),
      toast: `Reporting base currency switched to ${currency}. All views recalculated.`,
    };
  }

  updateFxRate(
    fromCurrency: CurrencyCode,
    toCurrency: CurrencyCode,
    rate: number,
  ): { snapshot: FinanceSnapshot; toast: string } {
    if (fromCurrency === toCurrency) {
      return {
        snapshot: this.getSnapshot(),
        toast: 'Same-currency FX rate is always 1.',
      };
    }

    if (!Number.isFinite(rate) || rate <= 0) {
      return {
        snapshot: this.getSnapshot(),
        toast: 'FX rate must be a positive number.',
      };
    }

    const rawInverse = 1 / rate;
    const inverseRate = Number(rawInverse.toFixed(6)) || rawInverse;
    if (!Number.isFinite(rawInverse) || !Number.isFinite(inverseRate) || inverseRate <= 0) {
      return {
        snapshot: this.getSnapshot(),
        toast: 'FX rate is out of representable range.',
      };
    }

    if (rate < MIN_FX_RATE || rate > MAX_FX_RATE) {
      return {
        snapshot: this.getSnapshot(),
        toast: 'FX rate must be between 0.000001 and 1,000,000.',
      };
    }

    let nextRates = upsertFxPair(this.state.fxRates, {
      fromCurrency,
      toCurrency,
      rateDate: '2026-11-24',
      rate,
      source: 'manual',
    });

    nextRates = upsertFxPair(nextRates, {
      fromCurrency: toCurrency,
      toCurrency: fromCurrency,
      rateDate: '2026-11-24',
      rate: inverseRate,
      source: 'manual',
    });

    this.state.fxRates = nextRates;

    return {
      snapshot: this.getSnapshot(),
      toast: `Updated FX rate: 1 ${fromCurrency} = ${rate} ${toCurrency} (1 ${toCurrency} = ${inverseRate} ${fromCurrency}).`,
    };
  }

  updateLlmConfig(llm: LlmConfig): { snapshot: FinanceSnapshot; toast: string } {
    this.state.config = { ...this.state.config, llm: cloneDeep(llm) };
    return {
      snapshot: this.getSnapshot(),
      toast: 'Saved LLM provider & per-stage routing configuration.',
    };
  }

  rerunLatestBatchWithCurrentModel(overrideModel?: string): RerunResult {
    const model =
      overrideModel?.trim() || this.state.config.llm.stages.categorization.model;
    const latestMonth = this.state.transactions.reduce(
      (max, tx) => (tx.monthKey > max ? tx.monthKey : max),
      MONTHS[MONTHS.length - 1],
    );

    let reprocessed = 0;
    this.state.transactions = this.state.transactions.map((tx) => {
      if (tx.monthKey !== latestMonth) return tx;
      if (
        tx.overrideCategoryId ||
        tx.overrideMemberIds ||
        tx.aiModel === 'deterministic-rule'
      ) {
        return tx;
      }
      reprocessed += 1;
      return { ...tx, aiModel: model };
    });

    return {
      reprocessed,
      model,
      snapshot: this.getSnapshot(),
    };
  }
}
