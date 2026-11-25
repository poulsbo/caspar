import { describe, expect, it } from 'vitest';
import {
  INITIAL_ACCOUNTS,
  INITIAL_BALANCE_SNAPSHOTS,
  INITIAL_CATEGORIES,
  INITIAL_FX_RATES,
  INITIAL_HOLDINGS,
  INITIAL_MEMBERS,
  INITIAL_TRANSACTIONS,
  MONTHS,
} from '../data/mockDataset';
import type { Account, BalanceSnapshot, FxRate, Transaction } from '../types/finance';
import {
  accountOwnershipMultiplier,
  compatibleCategoriesForTransaction,
  computeAggregatedHoldings,
  computeCashFlowForMonth,
  computeCategoryBehaviors,
  computeNetWorthForMonth,
  convertAmount,
  effectiveCategoryId,
  effectiveMemberIds,
  getFxRate,
  matchesMemberFilter,
  transactionBaseAmount,
} from './analytics';

describe('analytics.ts — FX conversion & settledBaseAmount precedence', () => {
  it('resolves identity, direct, inverse fallback, USD-pivot, and missing FX rates', () => {
    expect(getFxRate('USD', 'USD', INITIAL_FX_RATES)).toBe(1);
    expect(getFxRate('EUR', 'USD', INITIAL_FX_RATES)).toBe(1.09);
    expect(getFxRate('USD', 'EUR', INITIAL_FX_RATES)).toBe(0.9174);

    // Inverse fallback when only EUR->USD exists
    const eurOnly: FxRate[] = [
      {
        fromCurrency: 'EUR',
        toCurrency: 'USD',
        rateDate: '2026-11-24',
        rate: 1.09,
        source: 'auto',
      },
    ];
    expect(getFxRate('USD', 'EUR', eurOnly)).toBeCloseTo(1 / 1.09, 6);

    // USD-pivot cross-currency rates
    expect(getFxRate('EUR', 'GBP', INITIAL_FX_RATES)).toBeCloseTo(1.09 * 0.7874, 6);
    expect(getFxRate('GBP', 'CAD', INITIAL_FX_RATES)).toBeCloseTo(1.27 * 1.3889, 6);

    // Missing pair fallback
    expect(getFxRate('EUR', 'USD', [])).toBe(1);

    // Amount conversion
    expect(convertAmount(12400, 'EUR', 'USD', INITIAL_FX_RATES)).toBeCloseTo(13516, 2);
  });

  it('honors settledBaseAmount for USD base currency and converts natively for other base currencies', () => {
    const europcar = INITIAL_TRANSACTIONS.find((t) => t.id === 'tx-nov-europcar');
    expect(europcar).toBeDefined();

    const alteredRates: FxRate[] = INITIAL_FX_RATES.map((r) =>
      r.fromCurrency === 'EUR' && r.toCurrency === 'USD' ? { ...r, rate: 1.5 } : r,
    );

    // settledBaseAmount (-234.35) takes priority over EUR->USD rate when baseCurrency is USD
    expect(transactionBaseAmount(europcar!, 'USD', alteredRates)).toBe(-234.35);

    // Native EUR amount used when baseCurrency is EUR
    expect(transactionBaseAmount(europcar!, 'EUR', INITIAL_FX_RATES)).toBe(-215);

    // Cross-currency pivot used when baseCurrency is GBP
    expect(transactionBaseAmount(europcar!, 'GBP', INITIAL_FX_RATES)).toBeCloseTo(
      -215 * 1.09 * 0.7874,
      4,
    );
  });

  it('skips invalid non-positive or non-finite direct and inverse FX rates cleanly', () => {
    const validInverseOnly: FxRate = {
      fromCurrency: 'USD',
      toCurrency: 'EUR',
      rateDate: '2026-11-24',
      rate: 0.9174,
      source: 'manual',
    };

    for (const badRate of [0, -1.09, Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY]) {
      const ratesWithBadDirect: FxRate[] = [
        {
          fromCurrency: 'EUR',
          toCurrency: 'USD',
          rateDate: '2026-11-24',
          rate: badRate,
          source: 'manual',
        },
        validInverseOnly,
      ];
      expect(getFxRate('EUR', 'USD', ratesWithBadDirect)).toBeCloseTo(1 / 0.9174, 6);

      const ratesWithOnlyBadDirect: FxRate[] = [ratesWithBadDirect[0]];
      expect(getFxRate('EUR', 'USD', ratesWithOnlyBadDirect)).toBe(1);
    }

    // Invalid inverse rates (including Infinity and subnormal overflow 1e-309) fall back to 1
    for (const badInverse of [0, -0.9, Number.NaN, Number.POSITIVE_INFINITY, 1e-309]) {
      const ratesWithBadInverse: FxRate[] = [
        {
          fromCurrency: 'USD',
          toCurrency: 'EUR',
          rateDate: '2026-11-24',
          rate: badInverse,
          source: 'manual',
        },
      ];
      const resolved = getFxRate('EUR', 'USD', ratesWithBadInverse);
      expect(Number.isFinite(resolved)).toBe(true);
      expect(resolved).toBe(1);
    }
  });
});

describe('analytics.ts — COALESCE overrides, member filters, and ownership multipliers', () => {
  it('resolves COALESCE effective category and member attribution', () => {
    const baseTx = INITIAL_TRANSACTIONS.find((t) => t.id === 'tx-nov-apple')!;
    expect(effectiveCategoryId(baseTx)).toBe(baseTx.aiCategoryId);
    expect(effectiveMemberIds(baseTx)).toEqual(baseTx.aiMemberIds);

    const overridden: Transaction = {
      ...baseTx,
      overrideCategoryId: 'cat-giving',
      overrideMemberIds: ['m-jordan'],
    };
    expect(effectiveCategoryId(overridden)).toBe('cat-giving');
    expect(effectiveMemberIds(overridden)).toEqual(['m-jordan']);

    const nullOverride: Transaction = {
      ...baseTx,
      overrideCategoryId: null,
      overrideMemberIds: null,
    };
    expect(effectiveCategoryId(nullOverride)).toBe(baseTx.aiCategoryId);
    expect(effectiveMemberIds(nullOverride)).toEqual(baseTx.aiMemberIds);
  });

  it('evaluates matchesMemberFilter and accountOwnershipMultiplier accurately', () => {
    expect(matchesMemberFilter('ALL', 'EVERYONE')).toBe(true);
    expect(matchesMemberFilter(['m-alex'], 'EVERYONE')).toBe(true);
    expect(matchesMemberFilter('ALL', 'SHARED')).toBe(true);
    expect(matchesMemberFilter(['m-alex'], 'SHARED')).toBe(false);
    expect(matchesMemberFilter(['m-alex'], 'm-alex')).toBe(true);
    expect(matchesMemberFilter(['m-alex', 'm-jordan'], 'm-alex')).toBe(true);
    expect(matchesMemberFilter('ALL', 'm-alex')).toBe(false);
    expect(matchesMemberFilter(['m-jordan'], 'm-alex')).toBe(false);

    const jointAcc = INITIAL_ACCOUNTS.find((a) => a.id === 'acc-checking')!;
    const alexSoloAcc = INITIAL_ACCOUNTS.find((a) => a.id === 'acc-fidelity-alex')!;
    expect(accountOwnershipMultiplier(jointAcc, 'EVERYONE')).toBe(1);
    expect(accountOwnershipMultiplier(jointAcc, 'SHARED')).toBe(1);
    expect(accountOwnershipMultiplier(jointAcc, 'm-alex')).toBe(0.5);
    expect(accountOwnershipMultiplier(jointAcc, 'm-maya')).toBe(0);
    expect(accountOwnershipMultiplier(alexSoloAcc, 'SHARED')).toBe(0);
    expect(accountOwnershipMultiplier(alexSoloAcc, 'm-alex')).toBe(1);
    expect(accountOwnershipMultiplier(alexSoloAcc, 'm-jordan')).toBe(0);
  });
});

describe('analytics.ts — computeNetWorthForMonth', () => {
  it('slices 2026-11 net worth proportionally by member ownership and satisfies additive partition', () => {
    const everyone = computeNetWorthForMonth(
      '2026-11',
      INITIAL_ACCOUNTS,
      INITIAL_BALANCE_SNAPSHOTS,
      'USD',
      INITIAL_FX_RATES,
      'EVERYONE',
    );
    expect(everyone).toEqual({
      total: 720166,
      liquidCash: 78736,
      taxableInvestments: 198450,
      retirement: 256800,
      realAssets: 685000,
      liabilities: -498820,
    });

    const shared = computeNetWorthForMonth(
      '2026-11',
      INITIAL_ACCOUNTS,
      INITIAL_BALANCE_SNAPSHOTS,
      'USD',
      INITIAL_FX_RATES,
      'SHARED',
    );
    expect(shared.total).toBe(463366);
    expect(shared.retirement).toBe(0);
    expect(shared.liquidCash).toBe(everyone.liquidCash);
    expect(shared.taxableInvestments).toBe(everyone.taxableInvestments);
    expect(shared.realAssets).toBe(everyone.realAssets);
    expect(shared.liabilities).toBe(everyone.liabilities);

    const alex = computeNetWorthForMonth(
      '2026-11',
      INITIAL_ACCOUNTS,
      INITIAL_BALANCE_SNAPSHOTS,
      'USD',
      INITIAL_FX_RATES,
      'm-alex',
    );
    expect(alex).toEqual({
      total: 395883,
      liquidCash: 39368,
      taxableInvestments: 99225,
      retirement: 164200,
      realAssets: 342500,
      liabilities: -249410,
    });

    const jordan = computeNetWorthForMonth(
      '2026-11',
      INITIAL_ACCOUNTS,
      INITIAL_BALANCE_SNAPSHOTS,
      'USD',
      INITIAL_FX_RATES,
      'm-jordan',
    );
    expect(jordan).toEqual({
      total: 324283,
      liquidCash: 39368,
      taxableInvestments: 99225,
      retirement: 92600,
      realAssets: 342500,
      liabilities: -249410,
    });

    // Additive ownership partition invariant
    expect(alex.total + jordan.total).toBe(everyone.total);

    const maya = computeNetWorthForMonth(
      '2026-11',
      INITIAL_ACCOUNTS,
      INITIAL_BALANCE_SNAPSHOTS,
      'USD',
      INITIAL_FX_RATES,
      'm-maya',
    );
    expect(maya).toEqual({
      total: 0,
      liquidCash: 0,
      taxableInvestments: 0,
      retirement: 0,
      realAssets: 0,
      liabilities: 0,
    });
  });

  it('converts multi-currency balances accurately to EUR base currency', () => {
    const eurNw = computeNetWorthForMonth(
      '2026-11',
      INITIAL_ACCOUNTS,
      INITIAL_BALANCE_SNAPSHOTS,
      'EUR',
      INITIAL_FX_RATES,
      'EVERYONE',
    );
    // $706,650 USD accounts * 0.9174 + €12,400 native EUR account
    expect(eurNw.total).toBeCloseTo(660680.71, 2);
  });

  it('preserves smooth equity transition across the June 2026 home purchase and carries forward mid-series snapshots', () => {
    const may = computeNetWorthForMonth(
      '2026-05',
      INITIAL_ACCOUNTS,
      INITIAL_BALANCE_SNAPSHOTS,
      'USD',
      INITIAL_FX_RATES,
      'EVERYONE',
    );
    expect(may.realAssets).toBe(0);
    expect(may.liabilities).toBe(-4120);
    expect(may.liquidCash).toBe(204745);
    expect(may.total).toBe(608925);

    const june = computeNetWorthForMonth(
      '2026-06',
      INITIAL_ACCOUNTS,
      INITIAL_BALANCE_SNAPSHOTS,
      'USD',
      INITIAL_FX_RATES,
      'EVERYONE',
    );
    expect(june.realAssets).toBe(650000);
    expect(june.liabilities).toBe(-524680);
    expect(june.liquidCash).toBe(67472);
    expect(june.total).toBe(608092);

    // Mid-series life event dated 2026-08 (+40k asset, -25k loan => +15k net equity)
    const extraAccounts: Account[] = [
      ...INITIAL_ACCOUNTS,
      {
        id: 'acc-test-car',
        name: 'Test Vehicle',
        institution: 'One-Off Asset',
        type: 'real_asset',
        currency: 'USD',
        defaultMemberId: null,
        ownership: [
          { memberId: 'm-alex', sharePct: 50 },
          { memberId: 'm-jordan', sharePct: 50 },
        ],
      },
      {
        id: 'acc-test-loan',
        name: 'Test Auto Loan',
        institution: 'One-Off Liability',
        type: 'loan',
        currency: 'USD',
        defaultMemberId: null,
        ownership: [
          { memberId: 'm-alex', sharePct: 50 },
          { memberId: 'm-jordan', sharePct: 50 },
        ],
      },
    ];
    const extraSnapshots: BalanceSnapshot[] = [
      ...INITIAL_BALANCE_SNAPSHOTS,
      {
        id: 'bs-test-car-2026-08',
        accountId: 'acc-test-car',
        asOfDate: '2026-08-15',
        monthKey: '2026-08',
        balance: 40000,
        currency: 'USD',
        source: 'life_event',
      },
      {
        id: 'bs-test-loan-2026-08',
        accountId: 'acc-test-loan',
        asOfDate: '2026-08-15',
        monthKey: '2026-08',
        balance: -25000,
        currency: 'USD',
        source: 'life_event',
      },
    ];

    for (const month of MONTHS) {
      const base = computeNetWorthForMonth(
        month,
        INITIAL_ACCOUNTS,
        INITIAL_BALANCE_SNAPSHOTS,
        'USD',
        INITIAL_FX_RATES,
      );
      const updated = computeNetWorthForMonth(
        month,
        extraAccounts,
        extraSnapshots,
        'USD',
        INITIAL_FX_RATES,
      );
      const expectedDelta = month < '2026-08' ? 0 : 15000;
      expect(updated.total - base.total).toBe(expectedDelta);
    }
  });
});

describe('analytics.ts — computeAggregatedHoldings', () => {
  it('groups holdings across brokerages by symbol, reconciles to net worth, and partitions by member', () => {
    const everyone = computeAggregatedHoldings(
      INITIAL_HOLDINGS,
      INITIAL_ACCOUNTS,
      'USD',
      INITIAL_FX_RATES,
      'EVERYONE',
    );
    const nw = computeNetWorthForMonth(
      '2026-11',
      INITIAL_ACCOUNTS,
      INITIAL_BALANCE_SNAPSHOTS,
      'USD',
      INITIAL_FX_RATES,
      'EVERYONE',
    );

    expect(everyone.totalPortfolioBase).toBe(455250);
    expect(everyone.totalPortfolioBase).toBe(nw.taxableInvestments + nw.retirement);

    const vti = everyone.items.find((i) => i.symbol === 'VTI')!;
    expect(vti.totalQuantity).toBe(910);
    expect(vti.totalValueBase).toBe(268450);
    expect(vti.accounts).toHaveLength(3);
    expect(vti.weightPct).toBeCloseTo(58.97, 2);

    const vxus = everyone.items.find((i) => i.symbol === 'VXUS')!;
    expect(vxus.totalQuantity).toBe(1020);
    expect(vxus.totalValueBase).toBe(66300);
    expect(vxus.accounts).toHaveLength(2);
    expect(vxus.weightPct).toBeCloseTo(14.56, 2);

    const aapl = everyone.items.find((i) => i.symbol === 'AAPL')!;
    expect(aapl.totalQuantity).toBe(170);
    expect(aapl.totalValueBase).toBe(39100);
    expect(aapl.accounts).toHaveLength(2);

    const bnd = everyone.items.find((i) => i.symbol === 'BND')!;
    expect(bnd.totalQuantity).toBe(490);
    expect(bnd.totalValueBase).toBe(36260);
    expect(bnd.accounts).toHaveLength(2);

    const msft = everyone.items.find((i) => i.symbol === 'MSFT')!;
    expect(msft.totalQuantity).toBe(65);
    expect(msft.totalValueBase).toBe(28600);
    expect(msft.accounts).toHaveLength(1);

    const totalWeight = everyone.items.reduce((sum, item) => sum + item.weightPct, 0);
    expect(totalWeight).toBeCloseTo(100, 6);

    const shared = computeAggregatedHoldings(
      INITIAL_HOLDINGS,
      INITIAL_ACCOUNTS,
      'USD',
      INITIAL_FX_RATES,
      'SHARED',
    );
    expect(shared.totalPortfolioBase).toBe(198450);
    expect(shared.items).toHaveLength(5);

    const alex = computeAggregatedHoldings(
      INITIAL_HOLDINGS,
      INITIAL_ACCOUNTS,
      'USD',
      INITIAL_FX_RATES,
      'm-alex',
    );
    expect(alex.totalPortfolioBase).toBe(263425);
    expect(alex.items.find((i) => i.symbol === 'VTI')!.totalQuantity).toBe(525);

    const jordan = computeAggregatedHoldings(
      INITIAL_HOLDINGS,
      INITIAL_ACCOUNTS,
      'USD',
      INITIAL_FX_RATES,
      'm-jordan',
    );
    expect(jordan.totalPortfolioBase).toBe(191825);
    expect(jordan.items.find((i) => i.symbol === 'VTI')!.totalQuantity).toBe(385);

    expect(alex.totalPortfolioBase + jordan.totalPortfolioBase).toBe(
      everyone.totalPortfolioBase,
    );

    const maya = computeAggregatedHoldings(
      INITIAL_HOLDINGS,
      INITIAL_ACCOUNTS,
      'USD',
      INITIAL_FX_RATES,
      'm-maya',
    );
    expect(maya.totalPortfolioBase).toBe(0);
    expect(maya.items).toEqual([]);
  });
});

describe('analytics.ts — computeCashFlowForMonth', () => {
  it('excludes internal transfers and toggles one-off life event outflows cleanly', () => {
    const juneExcl = computeCashFlowForMonth(
      '2026-06',
      INITIAL_TRANSACTIONS,
      INITIAL_CATEGORIES,
      'USD',
      INITIAL_FX_RATES,
      { memberFilter: 'EVERYONE', includeOneOffs: false },
    );
    expect(juneExcl.inflows).toBe(14500);
    expect(juneExcl.operatingOutflows).toBe(8309);
    expect(juneExcl.savingsInvestments).toBe(2400);
    expect(juneExcl.oneOffOutflows).toBe(130000);
    expect(juneExcl.netCashFlow).toBe(3791);
    expect(juneExcl.savingsRatePct).toBeCloseTo(42.7, 2);

    const juneIncl = computeCashFlowForMonth(
      '2026-06',
      INITIAL_TRANSACTIONS,
      INITIAL_CATEGORIES,
      'USD',
      INITIAL_FX_RATES,
      { memberFilter: 'EVERYONE', includeOneOffs: true },
    );
    expect(juneIncl.operatingOutflows).toBe(8309);
    expect(juneIncl.oneOffOutflows).toBe(130000);
    expect(juneIncl.netCashFlow).toBe(-126209);
    expect(juneIncl.savingsRatePct).toBe(0);

    const nov = computeCashFlowForMonth(
      '2026-11',
      INITIAL_TRANSACTIONS,
      INITIAL_CATEGORIES,
      'USD',
      INITIAL_FX_RATES,
      { memberFilter: 'EVERYONE', includeOneOffs: false },
    );
    expect(nov.inflows).toBe(14772.5);
    expect(nov.operatingOutflows).toBeCloseTo(11337.35, 2);
    expect(nov.savingsInvestments).toBe(2500);
    expect(nov.netCashFlow).toBeCloseTo(935.15, 2);
    expect(nov.savingsRatePct).toBeCloseTo(23.25, 2);

    // Removing internal transfers produces identical cash flow
    const withoutTransfers = INITIAL_TRANSACTIONS.filter(
      (tx) => tx.id !== 'tx-xfer-out-2026-11' && tx.id !== 'tx-xfer-in-2026-11',
    );
    const novNoXfer = computeCashFlowForMonth(
      '2026-11',
      withoutTransfers,
      INITIAL_CATEGORIES,
      'USD',
      INITIAL_FX_RATES,
      { memberFilter: 'EVERYONE', includeOneOffs: false },
    );
    expect(novNoXfer).toEqual(nov);
  });

  it('filters cash flow accurately by household member', () => {
    const alex = computeCashFlowForMonth(
      '2026-11',
      INITIAL_TRANSACTIONS,
      INITIAL_CATEGORIES,
      'USD',
      INITIAL_FX_RATES,
      { memberFilter: 'm-alex', includeOneOffs: false },
    );
    expect(alex.inflows).toBe(7650);
    expect(alex.operatingOutflows).toBeCloseTo(2838.35, 2);

    const jordan = computeCashFlowForMonth(
      '2026-11',
      INITIAL_TRANSACTIONS,
      INITIAL_CATEGORIES,
      'USD',
      INITIAL_FX_RATES,
      { memberFilter: 'm-jordan', includeOneOffs: false },
    );
    expect(jordan.inflows).toBe(6850);
    expect(jordan.operatingOutflows).toBe(357);

    const maya = computeCashFlowForMonth(
      '2026-11',
      INITIAL_TRANSACTIONS,
      INITIAL_CATEGORIES,
      'USD',
      INITIAL_FX_RATES,
      { memberFilter: 'm-maya', includeOneOffs: false },
    );
    expect(maya.inflows).toBe(0);
    expect(maya.operatingOutflows).toBe(1945);
  });
});

describe('analytics.ts — computeCategoryBehaviors', () => {
  it('computes rolling median/MAD bands, sorts anomalies first, and preserves Nov Utilities above $100 threshold', () => {
    const items = computeCategoryBehaviors(
      '2026-11',
      MONTHS,
      INITIAL_TRANSACTIONS,
      INITIAL_CATEGORIES,
      INITIAL_MEMBERS,
      'USD',
      INITIAL_FX_RATES,
      { memberFilter: 'EVERYONE', includeOneOffs: false },
    );

    // 10 active expense categories (cat-giving omitted because $0 current & $0 prior)
    expect(items).toHaveLength(10);
    expect(items.some((i) => i.category.id === 'cat-giving')).toBe(false);

    // Anomalies-first ordering by currentAmount desc
    expect(items[0].category.id).toBe('cat-shopping');
    expect(items[0].status).toBe('above');
    expect(items[0].currentAmount).toBe(2764);
    expect(items[0].medianAmount).toBe(385);
    expect(items[0].bandLow).toBe(339);
    expect(items[0].bandHigh).toBe(431);

    expect(items[1].category.id).toBe('cat-utilities');
    expect(items[1].status).toBe('above');
    expect(items[1].currentAmount).toBe(342);
    expect(items[1].medianAmount).toBe(232);
    expect(items[1].bandLow).toBe(204);
    expect(items[1].bandHigh).toBe(260);
    expect(items[1].deltaPct).toBeCloseTo(47.41, 2);

    expect(items[2].category.id).toBe('cat-health');
    expect(items[2].status).toBe('above');
    expect(items[2].currentAmount).toBe(303);
    expect(items[2].medianAmount).toBe(125);
    expect(items[2].bandLow).toBe(110);
    expect(items[2].bandHigh).toBe(140);

    const travel = items.find((i) => i.category.id === 'cat-travel')!;
    expect(travel.status).toBe('new');
    expect(travel.currentAmount).toBeCloseTo(234.35, 2);

    const groceries = items.find((i) => i.category.id === 'cat-groceries')!;
    expect(groceries.status).toBe('in_band');
    expect(groceries.currentAmount).toBe(1182);
    expect(groceries.medianAmount).toBe(1140);
  });

  it('enforces the $100 USD-equivalent anomaly delta threshold at the exact boundary', () => {
    const months = ['2026-07', '2026-08', '2026-09', '2026-10', '2026-11'];
    const makeTx = (monthKey: string, amount: number): Transaction => ({
      id: `tx-synth-${monthKey}`,
      accountId: 'acc-sapphire',
      postedDate: `${monthKey}-15`,
      monthKey,
      amount: -amount,
      currency: 'USD',
      rawDescription: 'SYNTHETIC MERCHANT',
      normalizedMerchant: 'Synthetic Merchant',
      aiCategoryId: 'cat-giving',
      aiMemberIds: 'ALL',
      aiConfidence: 0.99,
      aiModel: 'gemini-2.5-flash',
      isInternalTransfer: false,
      isOneOffException: false,
    });

    const priorTxns = ['2026-07', '2026-08', '2026-09', '2026-10'].map((m) =>
      makeTx(m, 100),
    );

    // Current = $190 => delta = $90 (exceeds 25% cutoff of $125, but <= $100 threshold => in_band)
    const at90 = computeCategoryBehaviors(
      '2026-11',
      months,
      [...priorTxns, makeTx('2026-11', 190)],
      INITIAL_CATEGORIES,
      INITIAL_MEMBERS,
      'USD',
      INITIAL_FX_RATES,
      { memberFilter: 'EVERYONE', includeOneOffs: false },
    );
    expect(at90).toHaveLength(1);
    expect(at90[0].status).toBe('in_band');

    // Current = $200 => delta = $100 (strictly > $100 required => in_band)
    const at100 = computeCategoryBehaviors(
      '2026-11',
      months,
      [...priorTxns, makeTx('2026-11', 200)],
      INITIAL_CATEGORIES,
      INITIAL_MEMBERS,
      'USD',
      INITIAL_FX_RATES,
      { memberFilter: 'EVERYONE', includeOneOffs: false },
    );
    expect(at100[0].status).toBe('in_band');

    // Current = $201 => delta = $101 (> $100 and > $125 => above)
    const at101 = computeCategoryBehaviors(
      '2026-11',
      months,
      [...priorTxns, makeTx('2026-11', 201)],
      INITIAL_CATEGORIES,
      INITIAL_MEMBERS,
      'USD',
      INITIAL_FX_RATES,
      { memberFilter: 'EVERYONE', includeOneOffs: false },
    );
    expect(at101[0].status).toBe('above');
  });

  it('holds strict $100.00 and +25% anomaly boundaries without IEEE-754 drift across USD, EUR, GBP, and CAD', () => {
    const currencies = ['USD', 'EUR', 'GBP', 'CAD'] as const;
    const months = ['2026-04', '2026-05', '2026-06', '2026-07', '2026-08', '2026-09', '2026-10', '2026-11'];
    const priorMonths = months.slice(0, -1);

    const makeTx = (monthKey: string, amount: number): Transaction => ({
      id: `tx-mc-${monthKey}-${amount}`,
      accountId: 'acc-sapphire',
      postedDate: `${monthKey}-15`,
      monthKey,
      amount: -amount,
      currency: 'USD',
      rawDescription: 'BOUNDARY TEST',
      normalizedMerchant: 'Boundary Test',
      aiCategoryId: 'cat-giving',
      aiMemberIds: 'ALL',
      aiConfidence: 0.99,
      aiModel: 'gemini-2.5-flash',
      isInternalTransfer: false,
      isOneOffException: false,
    });

    for (const currency of currencies) {
      // Exact $99.99, $100.00, and $100.01 USD deltas at medians known to hit IEEE-754 drift (200, 300, 350)
      for (const med of [200, 300, 350]) {
        const priors = priorMonths.map((m) => makeTx(m, med));

        const at9999 = computeCategoryBehaviors(
          '2026-11',
          months,
          [...priors, makeTx('2026-11', med + 99.99)],
          INITIAL_CATEGORIES,
          INITIAL_MEMBERS,
          currency,
          INITIAL_FX_RATES,
          { memberFilter: 'EVERYONE', includeOneOffs: false },
        );
        expect(at9999[0].status).toBe('in_band');

        const at10000 = computeCategoryBehaviors(
          '2026-11',
          months,
          [...priors, makeTx('2026-11', med + 100)],
          INITIAL_CATEGORIES,
          INITIAL_MEMBERS,
          currency,
          INITIAL_FX_RATES,
          { memberFilter: 'EVERYONE', includeOneOffs: false },
        );
        expect(at10000[0].status).toBe('in_band');

        const at10001 = computeCategoryBehaviors(
          '2026-11',
          months,
          [...priors, makeTx('2026-11', med + 100.01)],
          INITIAL_CATEGORIES,
          INITIAL_MEMBERS,
          currency,
          INITIAL_FX_RATES,
          { memberFilter: 'EVERYONE', includeOneOffs: false },
        );
        expect(at10001[0].status).toBe('above');
      }

      // Exact +25% boundary (med=700, current=875 => delta=$175 > $100, exact +25% => in_band; 875.01 => above)
      const priors700 = priorMonths.map((m) => makeTx(m, 700));
      const exact25Pct = computeCategoryBehaviors(
        '2026-11',
        months,
        [...priors700, makeTx('2026-11', 875)],
        INITIAL_CATEGORIES,
        INITIAL_MEMBERS,
        currency,
        INITIAL_FX_RATES,
        { memberFilter: 'EVERYONE', includeOneOffs: false },
      );
      expect(exact25Pct[0].status).toBe('in_band');

      const above25Pct = computeCategoryBehaviors(
        '2026-11',
        months,
        [...priors700, makeTx('2026-11', 875.01)],
        INITIAL_CATEGORIES,
        INITIAL_MEMBERS,
        currency,
        INITIAL_FX_RATES,
        { memberFilter: 'EVERYONE', includeOneOffs: false },
      );
      expect(above25Pct[0].status).toBe('above');

      // Nov 2026 Utilities (+$110, +47.4%) remains 'above' across all 4 reporting currencies
      const realBehaviors = computeCategoryBehaviors(
        '2026-11',
        MONTHS,
        INITIAL_TRANSACTIONS,
        INITIAL_CATEGORIES,
        INITIAL_MEMBERS,
        currency,
        INITIAL_FX_RATES,
        { memberFilter: 'EVERYONE', includeOneOffs: false },
      );
      const utilities = realBehaviors.find((b) => b.category.id === 'cat-utilities')!;
      expect(utilities.status).toBe('above');
    }
  });

  it('prevents negative outflows from inflating inflows and positive inflows from double-counting as expense spending', () => {
    const baseCf = computeCashFlowForMonth(
      '2026-11',
      INITIAL_TRANSACTIONS,
      INITIAL_CATEGORIES,
      'USD',
      INITIAL_FX_RATES,
      { memberFilter: 'EVERYONE', includeOneOffs: false },
    );
    const baseBehaviors = computeCategoryBehaviors(
      '2026-11',
      MONTHS,
      INITIAL_TRANSACTIONS,
      INITIAL_CATEGORIES,
      INITIAL_MEMBERS,
      'USD',
      INITIAL_FX_RATES,
      { memberFilter: 'EVERYONE', includeOneOffs: false },
    );
    const baseShopping = baseBehaviors.find((b) => b.category.id === 'cat-shopping')!;

    // 1. Negative outflow (-$2,399 Apple Store) overridden to cat-income must NOT inflate inflows
    const withInvertedOutflow: Transaction[] = INITIAL_TRANSACTIONS.map((tx) =>
      tx.id === 'tx-nov-apple' ? { ...tx, overrideCategoryId: 'cat-income' } : tx,
    );
    const cfInverted = computeCashFlowForMonth(
      '2026-11',
      withInvertedOutflow,
      INITIAL_CATEGORIES,
      'USD',
      INITIAL_FX_RATES,
      { memberFilter: 'EVERYONE', includeOneOffs: false },
    );
    expect(cfInverted.inflows).toBeCloseTo(baseCf.inflows, 2);
    expect(cfInverted.operatingOutflows).toBeCloseTo(baseCf.operatingOutflows, 2);

    // 2. Positive inflow (+$415 dividend) overridden to cat-shopping must NOT double-count into Shopping behavior
    const dividendInShopping: Transaction = {
      id: 'tx-nov-div-shopping',
      accountId: 'acc-vanguard-taxable',
      postedDate: '2026-11-26',
      monthKey: '2026-11',
      amount: 415,
      currency: 'USD',
      rawDescription: 'VTI QUARTERLY DIVIDEND',
      normalizedMerchant: 'Vanguard Dividend (VTI)',
      aiCategoryId: 'cat-income',
      overrideCategoryId: 'cat-shopping',
      aiMemberIds: 'ALL',
      aiConfidence: 0.99,
      aiModel: 'claude-sonnet-4-5',
      isInternalTransfer: false,
      isOneOffException: false,
    };
    const withDividend = [...INITIAL_TRANSACTIONS, dividendInShopping];
    const cfWithDiv = computeCashFlowForMonth(
      '2026-11',
      withDividend,
      INITIAL_CATEGORIES,
      'USD',
      INITIAL_FX_RATES,
      { memberFilter: 'EVERYONE', includeOneOffs: false },
    );
    const behaviorsWithDiv = computeCategoryBehaviors(
      '2026-11',
      MONTHS,
      withDividend,
      INITIAL_CATEGORIES,
      INITIAL_MEMBERS,
      'USD',
      INITIAL_FX_RATES,
      { memberFilter: 'EVERYONE', includeOneOffs: false },
    );
    const shoppingAfterDiv = behaviorsWithDiv.find((b) => b.category.id === 'cat-shopping')!;
    expect(cfWithDiv.inflows).toBeCloseTo(baseCf.inflows + 415, 2);
    expect(cfWithDiv.operatingOutflows).toBeCloseTo(baseCf.operatingOutflows, 2);
    expect(shoppingAfterDiv.currentAmount).toBeCloseTo(baseShopping.currentAmount, 2);
    expect(shoppingAfterDiv.transactionCount).toBe(baseShopping.transactionCount);

    // Sum of all expense category behaviors reconciles with operatingOutflows
    const totalBehaviorSpend = behaviorsWithDiv.reduce((sum, b) => sum + b.currentAmount, 0);
    expect(totalBehaviorSpend).toBeCloseTo(cfWithDiv.operatingOutflows, 2);

    // 3. compatibleCategoriesForTransaction filters strictly by sign while preserving currentCategoryId
    const outflowCats = compatibleCategoriesForTransaction(INITIAL_CATEGORIES, 'outflow');
    expect(outflowCats.some((c) => c.kind === 'income')).toBe(false);
    expect(outflowCats.some((c) => c.kind === 'transfer')).toBe(false);
    expect(outflowCats.some((c) => c.kind === 'expense')).toBe(true);
    expect(outflowCats.some((c) => c.kind === 'savings_investment')).toBe(true);

    const inflowCats = compatibleCategoriesForTransaction(INITIAL_CATEGORIES, 'inflow');
    expect(inflowCats.every((c) => c.kind === 'income')).toBe(true);
    expect(inflowCats).toHaveLength(1);

    const preserved = compatibleCategoriesForTransaction(
      INITIAL_CATEGORIES,
      'outflow',
      'cat-income',
    );
    expect(preserved.some((c) => c.id === 'cat-income')).toBe(true);
  });
});
