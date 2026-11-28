import type {
  Account,
  BalanceSnapshot,
  Category,
  CurrencyCode,
  FxRate,
  HoldingSnapshot,
  HouseholdMember,
  MemberFilter,
  Transaction,
} from '../types/finance';

export const CURRENCY_SYMBOLS: Record<CurrencyCode, string> = {
  USD: '$',
  EUR: '€',
  GBP: '£',
  CAD: 'CA$',
};

export function getFxRate(
  from: CurrencyCode,
  to: CurrencyCode,
  fxRates: FxRate[],
): number {
  if (from === to) return 1;
  const direct = fxRates.find(
    (r) =>
      r.fromCurrency === from &&
      r.toCurrency === to &&
      Number.isFinite(r.rate) &&
      r.rate > 0,
  );
  if (direct) return direct.rate;

  const inverse = fxRates.find(
    (r) =>
      r.fromCurrency === to &&
      r.toCurrency === from &&
      Number.isFinite(r.rate) &&
      r.rate > 0 &&
      Number.isFinite(1 / r.rate),
  );
  if (inverse) return 1 / inverse.rate;

  // Pivot through USD if available
  if (from !== 'USD' && to !== 'USD') {
    const toUsd = getFxRate(from, 'USD', fxRates);
    const usdToTarget = getFxRate('USD', to, fxRates);
    return toUsd * usdToTarget;
  }
  return 1;
}

export function convertAmount(
  amount: number,
  from: CurrencyCode,
  to: CurrencyCode,
  fxRates: FxRate[],
): number {
  return amount * getFxRate(from, to, fxRates);
}

export function transactionBaseAmount(
  tx: Transaction,
  baseCurrency: CurrencyCode,
  fxRates: FxRate[],
): number {
  // If base currency is USD and statement already recorded settled USD amount, honor it directly
  if (baseCurrency === 'USD' && tx.settledBaseAmount !== undefined) {
    return tx.settledBaseAmount;
  }
  return convertAmount(tx.amount, tx.currency, baseCurrency, fxRates);
}

export function formatMoney(
  amount: number,
  currency: CurrencyCode,
  opts?: { compact?: boolean; signed?: boolean; decimals?: number },
): string {
  const abs = Math.abs(amount);
  const sign = amount < 0 ? '-' : opts?.signed && amount > 0 ? '+' : '';
  const sym = CURRENCY_SYMBOLS[currency] ?? `${currency} `;

  if (opts?.compact) {
    if (abs >= 1_000_000) return `${sign}${sym}${(abs / 1_000_000).toFixed(2)}M`;
    if (abs >= 1_000) return `${sign}${sym}${(abs / 1_000).toFixed(abs >= 100_000 ? 0 : 1)}k`;
  }

  const decimals = opts?.decimals ?? (abs < 100 && abs % 1 !== 0 ? 2 : 0);
  const formatted = abs.toLocaleString('en-US', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
  return `${sign}${sym}${formatted}`;
}

export function effectiveCategoryId(tx: Transaction): string {
  return tx.overrideCategoryId ?? tx.aiCategoryId;
}

export function effectiveMemberIds(tx: Transaction): string[] | 'ALL' {
  return tx.overrideMemberIds ?? tx.aiMemberIds;
}

export function matchesMemberFilter(
  memberIds: string[] | 'ALL',
  filter: MemberFilter,
): boolean {
  if (filter === 'EVERYONE') return true;
  if (filter === 'SHARED') return memberIds === 'ALL';
  if (memberIds === 'ALL') return false;
  return memberIds.includes(filter);
}

export function accountOwnershipMultiplier(
  account: Account,
  filter: MemberFilter,
): number {
  if (filter === 'EVERYONE') return 1;
  if (filter === 'SHARED') {
    return account.ownership.length > 1 ? 1 : 0;
  }
  const share = account.ownership.find((o) => o.memberId === filter);
  return share ? share.sharePct / 100 : 0;
}

export interface NetWorthBreakdown {
  total: number;
  liquidCash: number;
  taxableInvestments: number;
  retirement: number;
  realAssets: number;
  liabilities: number; // stored as negative
}

export function computeNetWorthForMonth(
  monthKey: string,
  accounts: Account[],
  snapshots: BalanceSnapshot[],
  baseCurrency: CurrencyCode,
  fxRates: FxRate[],
  memberFilter: MemberFilter = 'EVERYONE',
): NetWorthBreakdown {
  let liquidCash = 0;
  let taxableInvestments = 0;
  let retirement = 0;
  let realAssets = 0;
  let liabilities = 0;

  for (const acc of accounts) {
    const mult = accountOwnershipMultiplier(acc, memberFilter);
    if (mult === 0) continue;

    // Latest snapshot on or before monthKey
    const relevant = snapshots
      .filter((s) => s.accountId === acc.id && s.monthKey <= monthKey)
      .sort((a, b) => b.monthKey.localeCompare(a.monthKey));
    const latest = relevant[0];
    if (!latest) continue;

    const val = convertAmount(latest.balance, latest.currency, baseCurrency, fxRates) * mult;

    if (acc.type === 'checking' || acc.type === 'savings') {
      liquidCash += val;
    } else if (acc.type === 'brokerage') {
      taxableInvestments += val;
    } else if (acc.type === 'retirement') {
      retirement += val;
    } else if (acc.type === 'real_asset') {
      realAssets += val;
    } else if (acc.type === 'credit_card' || acc.type === 'loan') {
      liabilities += val;
    }
  }

  return {
    total: liquidCash + taxableInvestments + retirement + realAssets + liabilities,
    liquidCash,
    taxableInvestments,
    retirement,
    realAssets,
    liabilities,
  };
}

export interface AggregatedHolding {
  symbol: string;
  name: string;
  assetClass: HoldingSnapshot['assetClass'];
  totalQuantity: number;
  totalValueBase: number;
  weightPct: number;
  accounts: { accountId: string; accountName: string; quantity: number; valueBase: number }[];
}

export function computeAggregatedHoldings(
  holdings: HoldingSnapshot[],
  accounts: Account[],
  baseCurrency: CurrencyCode,
  fxRates: FxRate[],
  memberFilter: MemberFilter = 'EVERYONE',
): { items: AggregatedHolding[]; totalPortfolioBase: number } {
  const bySymbol = new Map<string, AggregatedHolding>();

  for (const h of holdings) {
    const acc = accounts.find((a) => a.id === h.accountId);
    if (!acc) continue;
    const mult = accountOwnershipMultiplier(acc, memberFilter);
    if (mult === 0) continue;

    const valueBase = convertAmount(h.marketValue, h.currency, baseCurrency, fxRates) * mult;
    const qty = h.quantity * mult;

    const existing = bySymbol.get(h.symbol);
    if (existing) {
      existing.totalQuantity += qty;
      existing.totalValueBase += valueBase;
      existing.accounts.push({
        accountId: acc.id,
        accountName: acc.name,
        quantity: qty,
        valueBase,
      });
    } else {
      bySymbol.set(h.symbol, {
        symbol: h.symbol,
        name: h.name,
        assetClass: h.assetClass,
        totalQuantity: qty,
        totalValueBase: valueBase,
        weightPct: 0,
        accounts: [
          {
            accountId: acc.id,
            accountName: acc.name,
            quantity: qty,
            valueBase,
          },
        ],
      });
    }
  }

  const items = Array.from(bySymbol.values()).sort(
    (a, b) => b.totalValueBase - a.totalValueBase,
  );
  const totalPortfolioBase = items.reduce((sum, i) => sum + i.totalValueBase, 0);
  for (const item of items) {
    item.weightPct = totalPortfolioBase > 0 ? (item.totalValueBase / totalPortfolioBase) * 100 : 0;
  }
  return { items, totalPortfolioBase };
}

export interface MonthlyCashFlow {
  monthKey: string;
  inflows: number;
  operatingOutflows: number;
  savingsInvestments: number;
  oneOffOutflows: number;
  netCashFlow: number;
  savingsRatePct: number;
}

export function computeCashFlowForMonth(
  monthKey: string,
  transactions: Transaction[],
  categories: Category[],
  baseCurrency: CurrencyCode,
  fxRates: FxRate[],
  opts: { memberFilter: MemberFilter; includeOneOffs: boolean },
): MonthlyCashFlow {
  let inflows = 0;
  let operatingOutflows = 0;
  let savingsInvestments = 0;
  let oneOffOutflows = 0;

  for (const tx of transactions) {
    if (tx.monthKey !== monthKey) continue;
    if (tx.isInternalTransfer) continue;

    const memIds = effectiveMemberIds(tx);
    if (!matchesMemberFilter(memIds, opts.memberFilter)) continue;

    const cat = categories.find((c) => c.id === effectiveCategoryId(tx));
    if (!cat || cat.kind === 'transfer') continue;

    const amt = transactionBaseAmount(tx, baseCurrency, fxRates);

    if (amt > 0) {
      inflows += amt;
    } else if (amt < 0) {
      if (cat.kind === 'savings_investment') {
        savingsInvestments += Math.abs(amt);
      } else if (tx.isOneOffException || tx.lifeEventId) {
        oneOffOutflows += Math.abs(amt);
      } else {
        operatingOutflows += Math.abs(amt);
      }
    }
  }

  const countedOutflows =
    operatingOutflows + (opts.includeOneOffs ? oneOffOutflows : 0);
  const netCashFlow = inflows - countedOutflows - savingsInvestments;
  const totalSaved = Math.max(0, inflows - countedOutflows);
  const savingsRatePct = inflows > 0 ? (totalSaved / inflows) * 100 : 0;

  return {
    monthKey,
    inflows,
    operatingOutflows,
    savingsInvestments,
    oneOffOutflows,
    netCashFlow,
    savingsRatePct,
  };
}

function median(values: number[]): number {
  if (values.length === 0) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 0
    ? (sorted[mid - 1] + sorted[mid]) / 2
    : sorted[mid];
}

export interface CategoryBehaviorItem {
  category: Category;
  currentAmount: number;
  medianAmount: number;
  bandLow: number;
  bandHigh: number;
  status: 'in_band' | 'above' | 'below' | 'new';
  deltaPct: number;
  transactionCount: number;
  memberSplit: { label: string; amount: number; color: string }[];
  excludedOneOffTotal: number;
}

export function computeCategoryBehaviors(
  currentMonth: string,
  allMonths: string[],
  transactions: Transaction[],
  categories: Category[],
  members: HouseholdMember[],
  baseCurrency: CurrencyCode,
  fxRates: FxRate[],
  opts: { memberFilter: MemberFilter; includeOneOffs: boolean },
): CategoryBehaviorItem[] {
  const priorMonths = allMonths.filter((m) => m < currentMonth);
  const expenseCategories = categories.filter((c) => c.kind === 'expense');

  const results: CategoryBehaviorItem[] = [];

  for (const category of expenseCategories) {
    let currentAmount = 0;
    let transactionCount = 0;
    let excludedOneOffTotal = 0;
    const splitMap = new Map<string, { label: string; amount: number; color: string }>();

    const currentTxns = transactions.filter((tx) => {
      if (tx.monthKey !== currentMonth || tx.isInternalTransfer) return false;
      if (tx.amount >= 0) return false;
      if (effectiveCategoryId(tx) !== category.id) return false;
      return matchesMemberFilter(effectiveMemberIds(tx), opts.memberFilter);
    });

    for (const tx of currentTxns) {
      const signedAmt = transactionBaseAmount(tx, baseCurrency, fxRates);
      if (signedAmt >= 0) continue;
      const amt = Math.abs(signedAmt);
      const isOneOff = tx.isOneOffException || Boolean(tx.lifeEventId);
      if (isOneOff && !opts.includeOneOffs) {
        excludedOneOffTotal += amt;
        continue;
      }
      currentAmount += amt;
      transactionCount += 1;

      const memIds = effectiveMemberIds(tx);
      const key = memIds === 'ALL' ? 'SHARED' : memIds.join(',');
      let label = 'Shared';
      let color = '#1f3b4d';
      if (memIds !== 'ALL') {
        const matched = memIds
          .map((id) => members.find((m) => m.id === id))
          .filter(Boolean) as HouseholdMember[];
        label = matched.map((m) => m.name).join(' & ') || 'Member';
        color = matched[0]?.accentColor ?? '#535855';
      }
      const prev = splitMap.get(key);
      if (prev) {
        prev.amount += amt;
      } else {
        splitMap.set(key, { label, amount: amt, color });
      }
    }

    // Prior monthly totals (excluding one-offs so baseline stays clean)
    const priorTotals = priorMonths.map((pm) => {
      return transactions
        .filter((tx) => {
          if (tx.monthKey !== pm || tx.isInternalTransfer) return false;
          if (tx.amount >= 0) return false;
          if (tx.isOneOffException || tx.lifeEventId) return false;
          if (effectiveCategoryId(tx) !== category.id) return false;
          return matchesMemberFilter(effectiveMemberIds(tx), opts.memberFilter);
        })
        .reduce((sum, tx) => {
          const signedAmt = transactionBaseAmount(tx, baseCurrency, fxRates);
          return signedAmt < 0 ? sum + Math.abs(signedAmt) : sum;
        }, 0);
    });

    const nonZeroPrior = priorTotals.filter((v) => v > 0);
    if (currentAmount === 0 && nonZeroPrior.length === 0 && excludedOneOffTotal === 0) {
      continue;
    }

    const med = median(nonZeroPrior);
    const deviations = nonZeroPrior.map((v) => Math.abs(v - med));
    const mad = median(deviations);
    const halfBand = Math.max(mad * 1.8, med * 0.12);
    const bandLow = Math.max(0, Math.round(med - halfBand));
    const bandHigh = Math.round(med + halfBand);

    const EPS = 1e-9;
    let status: CategoryBehaviorItem['status'] = 'in_band';
    if (nonZeroPrior.length < 2) {
      status = 'new';
    } else if (
      currentAmount > med + Math.max(2.5 * mad, med * 0.25) + EPS &&
      currentAmount - med > convertAmount(100, 'USD', baseCurrency, fxRates) + EPS
    ) {
      status = 'above';
    } else if (currentAmount < bandLow * 0.9) {
      status = 'below';
    }

    const deltaPct = med > 0 ? ((currentAmount - med) / med) * 100 : 0;

    results.push({
      category,
      currentAmount,
      medianAmount: med,
      bandLow,
      bandHigh,
      status,
      deltaPct,
      transactionCount,
      memberSplit: Array.from(splitMap.values()).sort((a, b) => b.amount - a.amount),
      excludedOneOffTotal,
    });
  }

  return results.sort((a, b) => {
    // Surface anomalies first, then sort by current spend
    if (a.status === 'above' && b.status !== 'above') return -1;
    if (b.status === 'above' && a.status !== 'above') return 1;
    return b.currentAmount - a.currentAmount;
  });
}

export function formatMonthLabel(monthKey: string): string {
  const [y, m] = monthKey.split('-');
  const names = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  return `${names[Number(m) - 1] ?? m} ${y}`;
}

export function formatMemberAttribution(
  memberIds: string[] | 'ALL',
  members: HouseholdMember[],
): string {
  if (memberIds === 'ALL') return 'Shared';
  const names = memberIds
    .map((id) => members.find((m) => m.id === id)?.name)
    .filter(Boolean);
  return names.length > 0 ? names.join(' & ') : 'Shared';
}

/**
 * Filter assignable categories by transaction sign so outflows cannot be mapped to income
 * and inflows cannot be mapped to expense categories (always preserving the current value).
 */
export function compatibleCategoriesForTransaction(
  categories: Category[],
  txSign: 'inflow' | 'outflow' | 'mixed',
  currentCategoryId?: string,
): Category[] {
  return categories.filter((c) => {
    if (currentCategoryId && c.id === currentCategoryId) return true;
    if (c.kind === 'transfer') return false;
    if (txSign === 'inflow') return c.kind === 'income';
    if (txSign === 'outflow') return c.kind === 'expense' || c.kind === 'savings_investment';
    return true;
  });
}
