import { describe, expect, it } from 'vitest';
import {
  INITIAL_ACCOUNTS,
  INITIAL_BALANCE_SNAPSHOTS,
  INITIAL_CATEGORIES,
  INITIAL_CONFIRMATIONS,
  INITIAL_FX_RATES,
  INITIAL_LIFE_EVENTS,
  INITIAL_MEMORY_RULES,
  INITIAL_STATEMENTS,
  INITIAL_TRANSACTIONS,
  SIMULATED_STATEMENTS,
} from '../data/mockDataset';
import { computeCashFlowForMonth, computeNetWorthForMonth, getFxRate } from '../lib/analytics';
import type { FinanceSnapshot } from './client';
import { MockApiClient } from './mockApiClient';

describe('MockApiClient — seed integrity, isolation & immutability', () => {
  it('ships all 14 default categories including Giving/Gifts and accurate simulated copy', () => {
    expect(INITIAL_CATEGORIES).toHaveLength(14);
    expect(INITIAL_CATEGORIES).toContainEqual({
      id: 'cat-giving',
      name: 'Giving/Gifts',
      kind: 'expense',
      isSystemDefault: true,
    });

    const sapphireSample = SIMULATED_STATEMENTS.find((s) => s.id === 'sim-sapphire-dec');
    expect(sapphireSample).toBeDefined();
    expect(sapphireSample!.summary).toMatch(/^3 new charges \(\$512\.00\)/);
  });

  it('isolates separate instances and prevents external mutation of returned snapshots', () => {
    const clientA = new MockApiClient();
    const clientB = new MockApiClient();

    clientA.updateBaseCurrency('EUR');
    clientA.deleteMemoryRule('mr-1');
    clientA.applyItemOverride('tx-nov-apple', { isOneOffException: true });

    const snapB = clientB.getSnapshot();
    expect(snapB.config.baseCurrency).toBe('USD');
    expect(snapB.memoryRules).toHaveLength(8);
    expect(snapB.transactions.find((t) => t.id === 'tx-nov-apple')!.isOneOffException).toBe(
      false,
    );

    // Mutate returned snapshot directly and ensure internal client state is unaffected
    snapB.memoryRules.pop();
    snapB.config.baseCurrency = 'GBP';
    snapB.fxRates[0].rate = 999;

    const freshB = clientB.getSnapshot();
    expect(freshB.memoryRules).toHaveLength(8);
    expect(freshB.config.baseCurrency).toBe('USD');
    expect(freshB.fxRates[0].rate).toBe(INITIAL_FX_RATES[0].rate);
    expect(
      INITIAL_TRANSACTIONS.find((t) => t.id === 'tx-nov-apple')!.isOneOffException,
    ).toBe(false);
  });
});

describe('MockApiClient — bidirectional FX sync', () => {
  it('syncs both forward and inverse FX pairs so EUR base currency reflects manual edits immediately', () => {
    const client = new MockApiClient();
    const { snapshot } = client.updateFxRate('EUR', 'USD', 1.25);

    const eurToUsd = snapshot.fxRates.find(
      (r) => r.fromCurrency === 'EUR' && r.toCurrency === 'USD',
    );
    const usdToEur = snapshot.fxRates.find(
      (r) => r.fromCurrency === 'USD' && r.toCurrency === 'EUR',
    );
    expect(eurToUsd?.rate).toBe(1.25);
    expect(eurToUsd?.source).toBe('manual');
    expect(usdToEur?.rate).toBe(0.8);
    expect(usdToEur?.source).toBe('manual');
    expect(getFxRate('USD', 'EUR', snapshot.fxRates)).toBe(0.8);

    const { snapshot: eurSnap } = client.updateBaseCurrency('EUR');
    const nwUsd = computeNetWorthForMonth(
      '2026-11',
      eurSnap.accounts,
      eurSnap.balanceSnapshots,
      'USD',
      eurSnap.fxRates,
    );
    const nwEur = computeNetWorthForMonth(
      '2026-11',
      eurSnap.accounts,
      eurSnap.balanceSnapshots,
      'EUR',
      eurSnap.fxRates,
    );
    expect(nwUsd.total).toBeCloseTo(722150, 2);
    expect(nwEur.total).toBeCloseTo(577720, 2);
    expect(nwEur.total).toBeCloseTo(nwUsd.total * 0.8, 2);
  });

  it('upserts missing cross-currency pairs and rejects invalid or same-currency rates', () => {
    const client = new MockApiClient();
    const { snapshot } = client.updateFxRate('EUR', 'GBP', 0.85);
    expect(
      snapshot.fxRates.find((r) => r.fromCurrency === 'EUR' && r.toCurrency === 'GBP')?.rate,
    ).toBe(0.85);
    expect(
      snapshot.fxRates.find((r) => r.fromCurrency === 'GBP' && r.toCurrency === 'EUR')?.rate,
    ).toBe(Number((1 / 0.85).toFixed(6)));

    const beforeCount = snapshot.fxRates.length;
    expect(client.updateFxRate('USD', 'USD', 2).snapshot.fxRates).toHaveLength(beforeCount);
    expect(client.updateFxRate('EUR', 'USD', 0).snapshot.fxRates.find(
      (r) => r.fromCurrency === 'EUR' && r.toCurrency === 'USD',
    )?.rate).toBe(1.09);
    expect(client.updateFxRate('EUR', 'USD', -1.2).snapshot.fxRates.find(
      (r) => r.fromCurrency === 'EUR' && r.toCurrency === 'USD',
    )?.rate).toBe(1.09);
    expect(client.updateFxRate('EUR', 'USD', Number.NaN).snapshot.fxRates.find(
      (r) => r.fromCurrency === 'EUR' && r.toCurrency === 'USD',
    )?.rate).toBe(1.09);
    expect(client.updateFxRate('EUR', 'USD', Number.POSITIVE_INFINITY).snapshot.fxRates.find(
      (r) => r.fromCurrency === 'EUR' && r.toCurrency === 'USD',
    )?.rate).toBe(1.09);

    // Subnormal/tiny positive finite rate whose inverse overflows to Infinity must be rejected cleanly
    for (const tinyRate of [1e-309, Number.MIN_VALUE]) {
      const overflowRes = client.updateFxRate('EUR', 'USD', tinyRate);
      expect(overflowRes.toast).toBe('FX rate is out of representable range.');
      expect(
        overflowRes.snapshot.fxRates.find(
          (r) => r.fromCurrency === 'EUR' && r.toCurrency === 'USD',
        )?.rate,
      ).toBe(1.09);
      const usdToEur = overflowRes.snapshot.fxRates.find(
        (r) => r.fromCurrency === 'USD' && r.toCurrency === 'EUR',
      )?.rate;
      expect(Number.isFinite(usdToEur)).toBe(true);
      expect(usdToEur).toBe(0.9174);
      const nwEur = computeNetWorthForMonth(
        '2026-11',
        overflowRes.snapshot.accounts,
        overflowRes.snapshot.balanceSnapshots,
        'EUR',
        overflowRes.snapshot.fxRates,
      );
      expect(Number.isFinite(nwEur.total)).toBe(true);
    }
  });
});

describe('MockApiClient — deterministic batch re-run & override protection', () => {
  it('returns exact reprocessed count, supports overrideModel, and protects overrides & deterministic rules', () => {
    const client = new MockApiClient();
    const firstRun = client.rerunLatestBatchWithCurrentModel();
    expect(firstRun.reprocessed).toBe(21);
    expect(firstRun.model).toBe(firstRun.snapshot.config.llm.stages.categorization.model);

    const deterministicNov = firstRun.snapshot.transactions.filter(
      (tx) => tx.monthKey === '2026-11' && tx.aiModel === 'deterministic-rule',
    );
    expect(deterministicNov).toHaveLength(8);

    // Apply 2 manual overrides on Nov AI-classified transactions
    const prevAppleModel = firstRun.snapshot.transactions.find(
      (t) => t.id === 'tx-nov-apple',
    )!.aiModel;
    const prevConedModel = firstRun.snapshot.transactions.find(
      (t) => t.id === 'tx-nov-coned',
    )!.aiModel;

    client.applyItemOverride('tx-nov-apple', { categoryId: 'cat-giving' });
    client.applyItemOverride('tx-nov-coned', { memberIds: ['m-alex'] });

    const secondRun = client.rerunLatestBatchWithCurrentModel('claude-sonnet-4-5');
    expect(secondRun.reprocessed).toBe(19);
    expect(secondRun.model).toBe('claude-sonnet-4-5');

    const appleAfter = secondRun.snapshot.transactions.find(
      (t) => t.id === 'tx-nov-apple',
    )!;
    expect(appleAfter.overrideCategoryId).toBe('cat-giving');
    expect(appleAfter.aiModel).toBe(prevAppleModel);

    const conedAfter = secondRun.snapshot.transactions.find(
      (t) => t.id === 'tx-nov-coned',
    )!;
    expect(conedAfter.overrideMemberIds).toEqual(['m-alex']);
    expect(conedAfter.aiModel).toBe(prevConedModel);

    const updatedWithSonnet = secondRun.snapshot.transactions.filter(
      (tx) => tx.monthKey === '2026-11' && tx.aiModel === 'claude-sonnet-4-5',
    );
    expect(updatedWithSonnet).toHaveLength(19);

    // Prior months (2026-04..2026-10) remain untouched
    const priorSonnet = secondRun.snapshot.transactions.filter(
      (tx) => tx.monthKey < '2026-11' && tx.aiModel === 'claude-sonnet-4-5',
    );
    expect(priorSonnet).toHaveLength(0);
  });
});

describe('MockApiClient — addLifeEvent historical monthKey & Net Worth propagation', () => {
  it('stamps mid-series event snapshots with eventDate monthKey and updates Net Worth from that month onward', () => {
    const client = new MockApiClient();
    const { snapshot } = client.addLifeEvent({
      title: 'Rivian R1S Purchase',
      eventDate: '2026-08-15',
      eventType: 'vehicle',
      assetName: 'Rivian R1S',
      assetValue: 40000,
      loanName: 'Auto Loan',
      loanValue: 25000,
      currency: 'USD',
      notes: 'Purchased family EV',
    });

    const assetAcc = snapshot.accounts.find((a) => a.name === 'Rivian R1S')!;
    const loanAcc = snapshot.accounts.find((a) => a.name === 'Auto Loan')!;
    expect(assetAcc.type).toBe('real_asset');
    expect(loanAcc.type).toBe('loan');

    const assetSnap = snapshot.balanceSnapshots.find((s) => s.accountId === assetAcc.id)!;
    const loanSnap = snapshot.balanceSnapshots.find((s) => s.accountId === loanAcc.id)!;
    expect(assetSnap.monthKey).toBe('2026-08');
    expect(assetSnap.id).toBe(`bs-${assetAcc.id}-2026-08`);
    expect(assetSnap.balance).toBe(40000);
    expect(loanSnap.monthKey).toBe('2026-08');
    expect(loanSnap.id).toBe(`bs-${loanAcc.id}-2026-08`);
    expect(loanSnap.balance).toBe(-25000);

    // Verify historical Net Worth trajectory
    const july = computeNetWorthForMonth(
      '2026-07',
      snapshot.accounts,
      snapshot.balanceSnapshots,
      'USD',
      snapshot.fxRates,
    );
    const aug = computeNetWorthForMonth(
      '2026-08',
      snapshot.accounts,
      snapshot.balanceSnapshots,
      'USD',
      snapshot.fxRates,
    );
    const nov = computeNetWorthForMonth(
      '2026-11',
      snapshot.accounts,
      snapshot.balanceSnapshots,
      'USD',
      snapshot.fxRates,
    );
    expect(july.total).toBe(630509);
    expect(aug.total).toBe(652025 + 15000);
    expect(nov.total).toBe(720166 + 15000);

    // Verify general_fact memory rule recorded
    expect(
      snapshot.memoryRules.some(
        (r) => r.ruleType === 'general_fact' && r.patternOrKey === 'Rivian R1S Purchase',
      ),
    ).toBe(true);
  });

  it('handles pre-series event dates and invalid date fallbacks safely', () => {
    const preSeriesClient = new MockApiClient();
    const { snapshot: preSnap } = preSeriesClient.addLifeEvent({
      title: 'Art Collection Valuation',
      eventDate: '2025-12-10',
      eventType: 'other',
      assetName: 'Art Collection',
      assetValue: 10000,
      currency: 'USD',
      notes: 'Prior-year appraisal',
    });
    const artAcc = preSnap.accounts.find((a) => a.name === 'Art Collection')!;
    const artSnap = preSnap.balanceSnapshots.find((s) => s.accountId === artAcc.id)!;
    expect(artSnap.monthKey).toBe('2025-12');

    const aprilBase = computeNetWorthForMonth(
      '2026-04',
      new MockApiClient().getSnapshot().accounts,
      new MockApiClient().getSnapshot().balanceSnapshots,
      'USD',
      INITIAL_FX_RATES,
    );
    const aprilWithArt = computeNetWorthForMonth(
      '2026-04',
      preSnap.accounts,
      preSnap.balanceSnapshots,
      'USD',
      preSnap.fxRates,
    );
    expect(aprilWithArt.total - aprilBase.total).toBe(10000);

    // Invalid date falls back to fallbackMonthKey or 2026-11
    const fallbackClient = new MockApiClient();
    const { snapshot: fb1 } = fallbackClient.addLifeEvent({
      title: 'Invalid Date Fallback Default',
      eventDate: 'not-a-date',
      eventType: 'other',
      assetName: 'Fallback Asset 1',
      assetValue: 5000,
      currency: 'USD',
      notes: 'Invalid date test',
    });
    const fbAcc1 = fb1.accounts.find((a) => a.name === 'Fallback Asset 1')!;
    expect(fb1.balanceSnapshots.find((s) => s.accountId === fbAcc1.id)!.monthKey).toBe(
      '2026-11',
    );

    const { snapshot: fb2 } = fallbackClient.addLifeEvent({
      title: 'Invalid Date Fallback Custom',
      eventDate: '2026-13-40',
      eventType: 'other',
      assetName: 'Fallback Asset 2',
      assetValue: 5000,
      currency: 'USD',
      notes: 'Custom fallback test',
      fallbackMonthKey: '2026-09',
    });
    const fbAcc2 = fb2.accounts.find((a) => a.name === 'Fallback Asset 2')!;
    expect(fb2.balanceSnapshots.find((s) => s.accountId === fbAcc2.id)!.monthKey).toBe(
      '2026-09',
    );
  });

  it('rejects impossible calendar dates, accepts valid leap/YYYY-MM dates, and sanitizes negative loans and non-finite metadata', () => {
    const client = new MockApiClient();

    // Impossible calendar dates & invalid day must fall back to fallbackMonthKey (never persisted verbatim)
    for (const badDate of ['2026-02-31', '2026-02-29', '2026-04-31', '2026-02-99']) {
      const assetName = `Asset ${badDate}`;
      const { snapshot } = client.addLifeEvent({
        title: `Bad Date ${badDate}`,
        eventDate: badDate,
        eventType: 'other',
        assetName,
        assetValue: 1000,
        currency: 'USD',
        notes: 'invalid calendar date',
        fallbackMonthKey: '2026-07',
      });
      const latestEvent = snapshot.lifeEvents[0];
      expect(latestEvent.eventDate).toBe('2026-07-01');
      const acc = snapshot.accounts.find((a) => a.name === assetName)!;
      expect(acc.lastValuationNote).toContain('2026-07-01');
      const snap = snapshot.balanceSnapshots.find((s) => s.accountId === acc.id)!;
      expect(snap.monthKey).toBe('2026-07');
      expect(snap.asOfDate).toBe('2026-07-01');
    }

    // Valid leap-year date and exact YYYY-MM month key are preserved cleanly
    const { snapshot: leapSnap } = client.addLifeEvent({
      title: 'Leap Day Event',
      eventDate: '2024-02-29',
      eventType: 'other',
      assetName: 'Leap Asset',
      assetValue: 2000,
      currency: 'USD',
      notes: 'leap year',
      fallbackMonthKey: '2026-07',
    });
    expect(leapSnap.lifeEvents[0].eventDate).toBe('2024-02-29');
    const leapAcc = leapSnap.accounts.find((a) => a.name === 'Leap Asset')!;
    expect(leapSnap.balanceSnapshots.find((s) => s.accountId === leapAcc.id)!.monthKey).toBe(
      '2024-02',
    );

    const { snapshot: ymSnap } = client.addLifeEvent({
      title: 'Month-Only Event',
      eventDate: '2026-08',
      eventType: 'other',
      assetName: 'Month Asset',
      assetValue: 3000,
      currency: 'USD',
      notes: 'month-only input',
      fallbackMonthKey: '2026-07',
    });
    expect(ymSnap.lifeEvents[0].eventDate).toBe('2026-08-01');
    const ymAcc = ymSnap.accounts.find((a) => a.name === 'Month Asset')!;
    expect(ymSnap.balanceSnapshots.find((s) => s.accountId === ymAcc.id)!.monthKey).toBe(
      '2026-08',
    );

    // Negative loanValue normalizes to a negative-balance loan account (-25000) and positive metadata (25000)
    const negLoanClient = new MockApiClient();
    const baseAugNw = computeNetWorthForMonth(
      '2026-08',
      negLoanClient.getSnapshot().accounts,
      negLoanClient.getSnapshot().balanceSnapshots,
      'USD',
      INITIAL_FX_RATES,
    );
    const { snapshot: negLoanSnap } = negLoanClient.addLifeEvent({
      title: 'Neg Loan Entry',
      eventDate: '2026-08-15',
      eventType: 'vehicle',
      loanName: 'Signed Auto Loan',
      loanValue: -25000,
      currency: 'USD',
      notes: 'user typed negative liability',
    });
    expect(negLoanSnap.lifeEvents[0].metadata).toEqual({ loanValue: 25000 });
    const negLoanAcc = negLoanSnap.accounts.find((a) => a.name === 'Signed Auto Loan')!;
    expect(negLoanAcc.type).toBe('loan');
    const negLoanBal = negLoanSnap.balanceSnapshots.find(
      (s) => s.accountId === negLoanAcc.id,
    )!;
    expect(negLoanBal.balance).toBe(-25000);
    expect(negLoanBal.monthKey).toBe('2026-08');
    const augAfterNegLoan = computeNetWorthForMonth(
      '2026-08',
      negLoanSnap.accounts,
      negLoanSnap.balanceSnapshots,
      'USD',
      negLoanSnap.fxRates,
    );
    expect(augAfterNegLoan.total - baseAugNw.total).toBe(-25000);

    // Non-finite / non-positive assetValue and non-finite / zero loanValue never enter metadata or create accounts
    const accountsBeforeBad = negLoanSnap.accounts.length;
    const { snapshot: badMetaSnap } = negLoanClient.addLifeEvent({
      title: 'Non-Finite Values',
      eventDate: '2026-08-15',
      eventType: 'other',
      assetName: 'Bad Asset',
      assetValue: Number.POSITIVE_INFINITY,
      loanName: 'Bad Loan',
      loanValue: Number.NaN,
      currency: 'USD',
      notes: 'non-finite test',
    });
    expect(badMetaSnap.lifeEvents[0].metadata).toEqual({});
    expect(badMetaSnap.accounts).toHaveLength(accountsBeforeBad);

    const { snapshot: negAssetSnap } = negLoanClient.addLifeEvent({
      title: 'Negative Asset & Zero Loan',
      eventDate: '2026-08-15',
      eventType: 'other',
      assetName: 'Neg Asset',
      assetValue: -5000,
      loanName: 'Zero Loan',
      loanValue: 0,
      currency: 'USD',
      notes: 'dropped values test',
    });
    expect(negAssetSnap.lifeEvents[0].metadata).toEqual({});
    expect(negAssetSnap.accounts).toHaveLength(accountsBeforeBad);
  });
});

describe('MockApiClient — ingestSimulatedStatement & duplicate upload guard', () => {
  it('ingests Vanguard PDF cleanly and blocks duplicate re-ingest to protect holdings reconciliation', () => {
    const client = new MockApiClient();
    const first = client.ingestSimulatedStatement('sim-vanguard-pdf');

    expect(first.ingested).toBe(true);
    expect(first.duplicate).toBe(false);
    expect(first.confirmationId).toBeDefined();
    expect(first.snapshot.statements).toHaveLength(5);
    expect(first.snapshot.transactions).toHaveLength(150);
    expect(first.snapshot.confirmations).toHaveLength(6);

    const vanguardBal = first.snapshot.balanceSnapshots.find(
      (b) => b.accountId === 'acc-vanguard-taxable' && b.monthKey === '2026-11',
    )!.balance;
    expect(vanguardBal).toBe(201815);

    const vanguardHoldingsSum = first.snapshot.holdings
      .filter((h) => h.accountId === 'acc-vanguard-taxable')
      .reduce((sum, h) => sum + h.marketValue, 0);
    expect(vanguardHoldingsSum).toBe(201815);

    // Re-uploading the same sample (even under a renamed file) MUST be blocked with zero mutation
    const second = client.ingestSimulatedStatement(
      'sim-vanguard-pdf',
      'Vanguard_Renamed_Copy.pdf',
    );
    expect(second.ingested).toBe(false);
    expect(second.duplicate).toBe(true);
    expect(second.snapshot.statements).toHaveLength(5);
    expect(second.snapshot.transactions).toHaveLength(150);
    expect(second.snapshot.confirmations).toHaveLength(6);

    const vtiAfterDup = second.snapshot.holdings.find(
      (h) => h.accountId === 'acc-vanguard-taxable' && h.symbol === 'VTI',
    )!;
    const vmfxxAfterDup = second.snapshot.holdings.find(
      (h) => h.accountId === 'acc-vanguard-taxable' && h.symbol === 'VMFXX',
    )!;
    expect(vtiAfterDup.quantity).toBe(400);
    expect(vmfxxAfterDup.quantity).toBe(7135);
    const sumAfterDup = second.snapshot.holdings
      .filter((h) => h.accountId === 'acc-vanguard-taxable')
      .reduce((sum, h) => sum + h.marketValue, 0);
    expect(sumAfterDup).toBe(201815);
  });

  it('ingests Sapphire PDF and Wise EUR CSV, and blocks pre-existing statement filenames', () => {
    const client = new MockApiClient();

    // Pre-existing filename from INITIAL_STATEMENTS must be blocked
    const dupInitial = client.ingestSimulatedStatement(
      'sim-sapphire-dec',
      'Chase_Sapphire_2026-11.pdf',
    );
    expect(dupInitial.ingested).toBe(false);
    expect(dupInitial.duplicate).toBe(true);
    expect(dupInitial.snapshot.statements).toHaveLength(4);

    // Fresh Sapphire supplemental ingest adds 3 txns totaling -$512
    const sapphire = client.ingestSimulatedStatement('sim-sapphire-dec');
    expect(sapphire.ingested).toBe(true);
    expect(sapphire.duplicate).toBe(false);
    expect(sapphire.snapshot.transactions).toHaveLength(152);
    const sapphireBal = sapphire.snapshot.balanceSnapshots.find(
      (b) => b.accountId === 'acc-sapphire' && b.monthKey === '2026-11',
    )!.balance;
    expect(sapphireBal).toBe(-6932);

    const sapphireDup = client.ingestSimulatedStatement('sim-sapphire-dec');
    expect(sapphireDup.ingested).toBe(false);
    expect(sapphireDup.duplicate).toBe(true);
    expect(sapphireDup.snapshot.transactions).toHaveLength(152);

    // Wise EUR CSV ingest adds 2 EUR txns (+380 net)
    const wise = client.ingestSimulatedStatement('sim-wise-eur');
    expect(wise.ingested).toBe(true);
    expect(wise.duplicate).toBe(false);
    expect(wise.snapshot.transactions).toHaveLength(154);
    const wiseBal = wise.snapshot.balanceSnapshots.find(
      (b) => b.accountId === 'acc-wise-eur' && b.monthKey === '2026-11',
    )!.balance;
    expect(wiseBal).toBe(12780);
  });

  it('rejects unknown sampleId cleanly with zero state mutation before and after ingesting sim-sapphire-dec', () => {
    const client = new MockApiClient();
    const before = client.getSnapshot();

    const unknownBefore = client.ingestSimulatedStatement('sim-nonexistent-id-xyz');
    expect(unknownBefore.ingested).toBe(false);
    expect(unknownBefore.duplicate).toBe(false);
    expect(unknownBefore.statementLabel).toBe('sim-nonexistent-id-xyz');
    expect(unknownBefore.toast).toBe('Unknown statement sample "sim-nonexistent-id-xyz".');
    expect(unknownBefore.snapshot).toEqual(before);

    // Even after sim-sapphire-dec is ingested, unknown sampleId must NOT falsely report duplicate
    const sapphire = client.ingestSimulatedStatement('sim-sapphire-dec');
    expect(sapphire.ingested).toBe(true);
    const afterSapphire = client.getSnapshot();

    const unknownAfter = client.ingestSimulatedStatement('totally-bogus-sample');
    expect(unknownAfter.ingested).toBe(false);
    expect(unknownAfter.duplicate).toBe(false);
    expect(unknownAfter.statementLabel).toBe('totally-bogus-sample');
    expect(unknownAfter.toast).toBe('Unknown statement sample "totally-bogus-sample".');
    expect(unknownAfter.snapshot).toEqual(afterSapphire);
  });
});

describe('MockApiClient — overrides, confirmations, memory rules & LLM config', () => {
  it('distinguishes rule-level overrides from single-item overrides', () => {
    const client = new MockApiClient();

    const ruleRes = client.applyRuleOverride('Costco Wholesale', 'cat-groceries', 'ALL');
    expect(ruleRes.updatedCount).toBe(3);
    const costcoTxns = ruleRes.snapshot.transactions.filter(
      (t) => t.normalizedMerchant === 'Costco Wholesale',
    );
    expect(costcoTxns).toHaveLength(3);
    for (const tx of costcoTxns) {
      expect(tx.overrideCategoryId).toBe('cat-groceries');
      expect(tx.overrideMemberIds).toBe('ALL');
    }
    expect(ruleRes.snapshot.memoryRules).toHaveLength(9);

    // Re-applying rule override replaces existing rule rather than duplicating
    const ruleRes2 = client.applyRuleOverride('Costco Wholesale', 'cat-shopping', ['m-alex']);
    expect(ruleRes2.snapshot.memoryRules).toHaveLength(9);
    expect(ruleRes2.snapshot.memoryRules[0].categoryId).toBe('cat-shopping');
    expect(ruleRes2.snapshot.memoryRules[0].memberIds).toEqual(['m-alex']);

    // Single-item override leaves memoryRules untouched and excludes one-off from operating cash flow
    const rulesBeforeItem = ruleRes2.snapshot.memoryRules.length;
    const itemRes = client.applyItemOverride('tx-nov-apple', {
      categoryId: 'cat-giving',
      isOneOffException: true,
    });
    expect(itemRes.snapshot.memoryRules).toHaveLength(rulesBeforeItem);
    const appleTx = itemRes.snapshot.transactions.find((t) => t.id === 'tx-nov-apple')!;
    expect(appleTx.overrideCategoryId).toBe('cat-giving');
    expect(appleTx.isOneOffException).toBe(true);

    const cfExcl = computeCashFlowForMonth(
      '2026-11',
      itemRes.snapshot.transactions,
      itemRes.snapshot.categories,
      'USD',
      itemRes.snapshot.fxRates,
      { memberFilter: 'EVERYONE', includeOneOffs: false },
    );
    expect(cfExcl.oneOffOutflows).toBe(2399);
    expect(cfExcl.operatingOutflows).toBeCloseTo(11337.35 - 2399, 2);
  });

  it('handles confirmation queue accept, edit, one-off, createRule=false, and dismiss flows', () => {
    const client = new MockApiClient();

    // Confirm recurring series (Equinox)
    const eqRes = client.confirmQueueItem('conf-equinox');
    expect(
      eqRes.snapshot.confirmations.find((c) => c.id === 'conf-equinox')!.status,
    ).toBe('confirmed');
    const eqRule = eqRes.snapshot.memoryRules.find(
      (r) => r.patternOrKey === 'Equinox Fitness',
    )!;
    expect(eqRule.ruleType).toBe('recurring_series');
    expect(eqRule.expectedBand).toEqual([180, 195]);

    // Confirm one-off exception (Apple)
    const appleRes = client.confirmQueueItem('conf-apple-oneoff');
    expect(
      appleRes.snapshot.confirmations.find((c) => c.id === 'conf-apple-oneoff')!.status,
    ).toBe('confirmed');
    expect(
      appleRes.snapshot.transactions.find((t) => t.id === 'tx-nov-apple')!.isOneOffException,
    ).toBe(true);
    expect(
      appleRes.snapshot.memoryRules.some(
        (r) => r.ruleType === 'general_fact' && r.patternOrKey.includes('One-Off:'),
      ),
    ).toBe(true);

    // Double-confirming a markOneOff item deduplicates its general_fact memory rule
    const oneOffRulesAfterFirst = appleRes.snapshot.memoryRules.filter((r) =>
      r.patternOrKey.toLowerCase().startsWith('one-off:'),
    );
    expect(oneOffRulesAfterFirst).toHaveLength(1);
    const appleRes2 = client.confirmQueueItem('conf-apple-oneoff');
    const oneOffRulesAfterSecond = appleRes2.snapshot.memoryRules.filter((r) =>
      r.patternOrKey.toLowerCase().startsWith('one-off:'),
    );
    expect(oneOffRulesAfterSecond).toHaveLength(1);

    // Edit category/member (Costco) -> status === 'edited'
    const costcoRes = client.confirmQueueItem('conf-costco', {
      categoryId: 'cat-shopping',
      memberIds: ['m-alex'],
    });
    expect(
      costcoRes.snapshot.confirmations.find((c) => c.id === 'conf-costco')!.status,
    ).toBe('edited');
    for (const id of ['tx-nov-costco-1', 'tx-nov-costco-2', 'tx-nov-costco-3']) {
      const tx = costcoRes.snapshot.transactions.find((t) => t.id === id)!;
      expect(tx.overrideCategoryId).toBe('cat-shopping');
      expect(tx.overrideMemberIds).toEqual(['m-alex']);
    }

    // Confirm with createRule: false on a rule-proposing item suppresses memory rule creation AND keeps note/toast truthful
    const noRuleClient = new MockApiClient();
    const rulesCountBefore = noRuleClient.getSnapshot().memoryRules.length;
    const noRuleRes = noRuleClient.confirmQueueItem('conf-equinox', { createRule: false });
    expect(noRuleRes.snapshot.memoryRules).toHaveLength(rulesCountBefore);
    const noRuleConf = noRuleRes.snapshot.confirmations.find((c) => c.id === 'conf-equinox')!;
    expect(noRuleConf.status).toBe('confirmed');
    expect(noRuleConf.resolvedNote).toBe('Confirmed and baseline acknowledged.');
    expect(noRuleConf.resolvedNote).not.toContain('Household Memory');
    expect(noRuleRes.toast).toBe('Confirmation recorded.');
    expect(noRuleRes.toast).not.toContain('Household Memory');
    expect(
      noRuleRes.snapshot.transactions.find((t) => t.id === 'tx-nov-equinox')!
        .overrideCategoryId,
    ).toBe('cat-health');

    // Dismiss with custom note
    const dismissRes = client.dismissQueueItem(
      'conf-utilities-drift',
      'Seasonal AC spike expected',
    );
    const utilConf = dismissRes.snapshot.confirmations.find(
      (c) => c.id === 'conf-utilities-drift',
    )!;
    expect(utilConf.status).toBe('dismissed');
    expect(utilConf.resolvedNote).toBe('Seasonal AC spike expected');
  });

  it('supports adding, toggling, deleting memory rules and updating LLM config', () => {
    const client = new MockApiClient();

    const added = client.addMemoryRule({
      ruleType: 'merchant_map',
      patternOrKey: 'Local Bakery',
      description: 'Classify Local Bakery as Dining (Shared).',
      categoryId: 'cat-dining',
      memberIds: 'ALL',
      source: 'user_override',
    });
    const newRule = added.snapshot.memoryRules[0];
    expect(newRule.patternOrKey).toBe('Local Bakery');
    expect(newRule.active).toBe(true);

    const toggledOff = client.toggleMemoryRule(newRule.id);
    expect(
      toggledOff.snapshot.memoryRules.find((r) => r.id === newRule.id)!.active,
    ).toBe(false);

    const toggledOn = client.toggleMemoryRule(newRule.id);
    expect(
      toggledOn.snapshot.memoryRules.find((r) => r.id === newRule.id)!.active,
    ).toBe(true);

    const deleted = client.deleteMemoryRule(newRule.id);
    expect(deleted.snapshot.memoryRules.some((r) => r.id === newRule.id)).toBe(false);

    const nextLlm = {
      ...deleted.snapshot.config.llm,
      stages: {
        ...deleted.snapshot.config.llm.stages,
        categorization: {
          provider: 'ollama' as const,
          model: 'llama3.3:70b',
          baseUrl: 'http://localhost:11434',
        },
      },
    };
    const llmRes = client.updateLlmConfig(nextLlm);
    expect(llmRes.snapshot.config.llm.stages.categorization.model).toBe('llama3.3:70b');
    expect(llmRes.snapshot.config.llm.stages.categorization.baseUrl).toBe(
      'http://localhost:11434',
    );
  });
});

function assertUniqueIdsAcrossAllCollections(snapshot: FinanceSnapshot): void {
  const collections: [string, { id: string }[]][] = [
    ['members', snapshot.members],
    ['accounts', snapshot.accounts],
    ['categories', snapshot.categories],
    ['balanceSnapshots', snapshot.balanceSnapshots],
    ['holdings', snapshot.holdings],
    ['statements', snapshot.statements],
    ['transactions', snapshot.transactions],
    ['lifeEvents', snapshot.lifeEvents],
    ['memoryRules', snapshot.memoryRules],
    ['confirmations', snapshot.confirmations],
  ];

  const globalIds = new Set<string>();
  for (const [name, items] of collections) {
    const ids = items.map((item) => item.id);
    expect(new Set(ids).size, `duplicate id in ${name}`).toBe(ids.length);
    for (const id of ids) {
      expect(globalIds.has(id), `cross-collection duplicate id "${id}" in ${name}`).toBe(false);
      globalIds.add(id);
    }
  }
}

describe('MockApiClient — collision-free ID generation across collections & custom seeds', () => {
  it('reproduces README Workflow #2 without mr-1..mr-8 collisions and isolates toggle/delete', () => {
    const client = new MockApiClient();
    const initialSnap = client.getSnapshot();
    const seededRuleIds = new Set(initialSnap.memoryRules.map((r) => r.id));
    expect(seededRuleIds).toEqual(
      new Set(['mr-1', 'mr-2', 'mr-3', 'mr-4', 'mr-5', 'mr-6', 'mr-7', 'mr-8']),
    );

    // Confirm Equinox Fitness (README Workflow #2) + additional pending confirmations
    const eqRes = client.confirmQueueItem('conf-equinox', { createRule: true });
    const equinoxRule = eqRes.snapshot.memoryRules.find(
      (r) => r.patternOrKey === 'Equinox Fitness',
    )!;
    expect(equinoxRule).toBeDefined();
    expect(seededRuleIds.has(equinoxRule.id)).toBe(false);
    expect(eqRes.snapshot.memoryRules).toHaveLength(9);
    assertUniqueIdsAcrossAllCollections(eqRes.snapshot);

    const costcoRes = client.confirmQueueItem('conf-costco', { createRule: true });
    const appleRes = client.confirmQueueItem('conf-apple-oneoff', { createRule: true });
    expect(appleRes.snapshot.memoryRules).toHaveLength(11);
    for (const pattern of ['Equinox Fitness', 'Costco Wholesale']) {
      const rule = appleRes.snapshot.memoryRules.find((r) => r.patternOrKey === pattern)!;
      expect(seededRuleIds.has(rule.id)).toBe(false);
    }
    const oneOffRule = appleRes.snapshot.memoryRules.find((r) =>
      r.patternOrKey.startsWith('One-Off:'),
    )!;
    expect(seededRuleIds.has(oneOffRule.id)).toBe(false);
    assertUniqueIdsAcrossAllCollections(costcoRes.snapshot);
    assertUniqueIdsAcrossAllCollections(appleRes.snapshot);

    // Toggling ONLY Equinox Fitness must NOT affect seed mr-1 (Trader Joe's) or any other rule
    const toggled = client.toggleMemoryRule(equinoxRule.id);
    expect(toggled.snapshot.memoryRules.find((r) => r.id === equinoxRule.id)!.active).toBe(false);
    const traderJoesAfterToggle = toggled.snapshot.memoryRules.find((r) => r.id === 'mr-1')!;
    expect(traderJoesAfterToggle.patternOrKey).toBe("Trader Joe's");
    expect(traderJoesAfterToggle.active).toBe(true);
    expect(toggled.snapshot.memoryRules.filter((r) => !r.active)).toHaveLength(1);

    // Deleting ONLY Equinox Fitness must decrement count by exactly 1 and preserve Trader Joe's (mr-1)
    const countBeforeDelete = toggled.snapshot.memoryRules.length;
    const deleted = client.deleteMemoryRule(equinoxRule.id);
    expect(deleted.snapshot.memoryRules).toHaveLength(countBeforeDelete - 1);
    expect(deleted.snapshot.memoryRules.some((r) => r.id === equinoxRule.id)).toBe(false);
    const traderJoesAfterDelete = deleted.snapshot.memoryRules.find((r) => r.id === 'mr-1')!;
    expect(traderJoesAfterDelete.patternOrKey).toBe("Trader Joe's");
    expect(traderJoesAfterDelete.active).toBe(true);
    assertUniqueIdsAcrossAllCollections(deleted.snapshot);

    // Deleting a seeded rule and creating a new rule must never re-issue the deleted seed ID
    client.deleteMemoryRule('mr-1');
    const afterRecreate = client.addMemoryRule({
      ruleType: 'merchant_map',
      patternOrKey: 'Corner Market',
      description: 'Classify Corner Market as Groceries.',
      categoryId: 'cat-groceries',
      memberIds: 'ALL',
      source: 'user_override',
    });
    expect(afterRecreate.snapshot.memoryRules[0].id).not.toBe('mr-1');
    expect(seededRuleIds.has(afterRecreate.snapshot.memoryRules[0].id)).toBe(false);
    assertUniqueIdsAcrossAllCollections(afterRecreate.snapshot);
  });

  it('maintains unique IDs across every entity collection under all mutations on default and colliding custom seeds', () => {
    // 1. Exercise every ID-generating mutation on the default seed
    const defaultClient = new MockApiClient();
    defaultClient.confirmQueueItem('conf-equinox', { createRule: true });
    defaultClient.confirmQueueItem('conf-apple-oneoff', { createRule: true });
    defaultClient.applyRuleOverride('Costco Wholesale', 'cat-groceries', 'ALL');
    defaultClient.addMemoryRule({
      ruleType: 'merchant_map',
      patternOrKey: 'Blue Bottle Coffee',
      description: 'Classify Blue Bottle Coffee as Dining.',
      categoryId: 'cat-dining',
      memberIds: ['m-alex'],
      source: 'user_override',
    });
    defaultClient.addLifeEvent({
      title: 'Family EV Purchase',
      eventDate: '2026-08-15',
      eventType: 'vehicle',
      assetName: '2026 Rivian R1S',
      assetValue: 72000,
      loanName: 'EV Auto Loan',
      loanValue: 45000,
      currency: 'USD',
      notes: 'Purchased electric SUV',
    });
    defaultClient.ingestSimulatedStatement('sim-sapphire-dec');
    defaultClient.ingestSimulatedStatement('sim-vanguard-pdf');
    const defaultFinal = defaultClient.ingestSimulatedStatement('sim-wise-eur').snapshot;
    assertUniqueIdsAcrossAllCollections(defaultFinal);

    // 2. Exercise every ID-generating mutation on a custom seed packed with colliding IDs
    const customClient = new MockApiClient({
      memoryRules: [
        ...INITIAL_MEMORY_RULES,
        {
          id: 'mr-9',
          ruleType: 'merchant_map',
          patternOrKey: 'Seed Rule 9',
          description: 'Colliding rule 9',
          source: 'user_confirmed',
          active: true,
          updatedAt: '2026-11-01',
        },
        {
          id: 'mr-le-1',
          ruleType: 'general_fact',
          patternOrKey: 'Seed Life Event Rule 1',
          description: 'Colliding mr-le-1',
          source: 'user_confirmed',
          active: true,
          updatedAt: '2026-11-01',
        },
        {
          id: 'mr-9999999999999',
          ruleType: 'general_fact',
          patternOrKey: 'Huge Suffix Seed',
          description: 'Suffix above jump cap must still never collide',
          source: 'user_confirmed',
          active: true,
          updatedAt: '2026-11-01',
        },
      ],
      lifeEvents: [
        ...INITIAL_LIFE_EVENTS,
        {
          id: 'le-1',
          title: 'Seed Life Event 1',
          eventDate: '2026-05-01',
          eventType: 'other',
          notes: 'Colliding le-1',
          metadata: {},
        },
      ],
      accounts: [
        ...INITIAL_ACCOUNTS,
        {
          id: 'acc-1',
          name: 'Seed Colliding Acc 1',
          institution: 'Seed Bank',
          type: 'checking',
          currency: 'USD',
          defaultMemberId: 'm-alex',
          ownership: [{ memberId: 'm-alex', sharePct: 100 }],
        },
        {
          id: 'acc-asset-1',
          name: 'Seed Colliding Asset 1',
          institution: 'One-Off Asset',
          type: 'real_asset',
          currency: 'USD',
          defaultMemberId: null,
          ownership: [{ memberId: 'm-alex', sharePct: 100 }],
        },
        {
          id: 'acc-loan-1',
          name: 'Seed Colliding Loan 1',
          institution: 'One-Off Liability',
          type: 'loan',
          currency: 'USD',
          defaultMemberId: null,
          ownership: [{ memberId: 'm-alex', sharePct: 100 }],
        },
      ],
      balanceSnapshots: [
        ...INITIAL_BALANCE_SNAPSHOTS,
        {
          id: 'bs-1',
          accountId: 'acc-1',
          asOfDate: '2026-11-01',
          monthKey: '2026-11',
          balance: 1000,
          currency: 'USD',
          source: 'manual',
        },
        {
          id: 'bs-acc-asset-2028-2026-08',
          accountId: 'acc-asset-1',
          asOfDate: '2026-08-01',
          monthKey: '2026-08',
          balance: 5000,
          currency: 'USD',
          source: 'life_event',
        },
      ],
      statements: [
        ...INITIAL_STATEMENTS,
        {
          id: 'stmt-sim-1',
          accountId: 'acc-1',
          fileName: 'Seed_Colliding_Stmt.pdf',
          fileHash: 'sha256:seed:stmt-1',
          periodStart: '2026-11-01',
          periodEnd: '2026-11-15',
          currency: 'USD',
          openingBalance: 1000,
          closingBalance: 1000,
          reconciliationStatus: 'verified',
          reconciliationDelta: 0,
          llmProvider: 'deterministic',
          llmModel: 'csv-parser',
          uploadedAt: '2026-11-16T00:00:00Z',
        },
      ],
      transactions: [
        ...INITIAL_TRANSACTIONS,
        {
          id: 'tx-sim-1',
          accountId: 'acc-1',
          postedDate: '2026-11-10',
          monthKey: '2026-11',
          amount: -25,
          currency: 'USD',
          rawDescription: 'SEED COLLIDING TX',
          normalizedMerchant: 'Seed Merchant',
          aiCategoryId: 'cat-dining',
          aiMemberIds: ['m-alex'],
          aiConfidence: 0.9,
          aiModel: 'gemini-2.5-flash',
          isInternalTransfer: false,
          isOneOffException: false,
        },
      ],
      confirmations: [
        ...INITIAL_CONFIRMATIONS,
        {
          id: 'conf-sim-1',
          itemType: 'low_confidence',
          status: 'pending',
          title: 'Seed Colliding Confirmation',
          summaryPrompt: 'Seed colliding confirmation',
          rationale: 'Seed test',
          severity: 'info',
          evidenceTransactionIds: ['tx-sim-1'],
          createdAt: '2026-11-16T00:00:00Z',
        },
      ],
    });

    // Run addLifeEvent first so reserveId exercises any colliding bs-acc-asset-<id>-2026-08
    const leRes = customClient.addLifeEvent({
      title: 'Custom Seed EV',
      eventDate: '2026-08-15',
      eventType: 'vehicle',
      assetName: 'Custom EV',
      assetValue: 50000,
      loanName: 'Custom EV Loan',
      loanValue: 30000,
      currency: 'USD',
      notes: 'Collision safety test',
    });
    assertUniqueIdsAcrossAllCollections(leRes.snapshot);
    const customEvAcc = leRes.snapshot.accounts.find((a) => a.name === 'Custom EV')!;
    const customEvSnap = leRes.snapshot.balanceSnapshots.find(
      (s) => s.accountId === customEvAcc.id,
    )!;
    expect(customEvSnap.id).not.toBe('bs-acc-asset-2028-2026-08');

    customClient.confirmQueueItem('conf-equinox', { createRule: true });
    customClient.applyRuleOverride('Costco Wholesale', 'cat-groceries', 'ALL');
    customClient.addMemoryRule({
      ruleType: 'merchant_map',
      patternOrKey: 'Custom Merchant',
      description: 'Custom rule',
      categoryId: 'cat-shopping',
      memberIds: 'ALL',
      source: 'user_override',
    });
    const customFinal = customClient.ingestSimulatedStatement('sim-sapphire-dec').snapshot;
    assertUniqueIdsAcrossAllCollections(customFinal);

    // All seeded colliding records remain present and intact
    expect(customFinal.memoryRules.some((r) => r.id === 'mr-1' && r.patternOrKey === "Trader Joe's")).toBe(true);
    expect(customFinal.memoryRules.some((r) => r.id === 'mr-9')).toBe(true);
    expect(customFinal.memoryRules.some((r) => r.id === 'mr-le-1')).toBe(true);
    expect(customFinal.memoryRules.some((r) => r.id === 'mr-9999999999999')).toBe(true);
    expect(customFinal.lifeEvents.some((l) => l.id === 'le-1')).toBe(true);
    expect(customFinal.accounts.some((a) => a.id === 'acc-1')).toBe(true);
    expect(customFinal.accounts.some((a) => a.id === 'acc-asset-1')).toBe(true);
    expect(customFinal.accounts.some((a) => a.id === 'acc-loan-1')).toBe(true);
    expect(customFinal.balanceSnapshots.some((b) => b.id === 'bs-1')).toBe(true);
    expect(customFinal.balanceSnapshots.some((b) => b.id === 'bs-acc-asset-2028-2026-08')).toBe(true);
    expect(customFinal.statements.some((s) => s.id === 'stmt-sim-1')).toBe(true);
    expect(customFinal.transactions.some((t) => t.id === 'tx-sim-1')).toBe(true);
    expect(customFinal.confirmations.some((c) => c.id === 'conf-sim-1')).toBe(true);
  });
});

describe('MockApiClient — adversarial bounds & memory rule upsert hardening', () => {
  it('enforces safe FX bounds [1e-6, 1e6] and rejects extreme finite rates without mutating state', () => {
    const client = new MockApiClient();
    const initialSnap = client.getSnapshot();

    for (const extremeRate of [1e305, 1e-305, 1e15, 1e7, 1e-7]) {
      const res = client.updateFxRate('EUR', 'USD', extremeRate);
      expect(res.toast).toContain('between 0.000001 and 1,000,000');
      expect(
        res.snapshot.fxRates.find((r) => r.fromCurrency === 'EUR' && r.toCurrency === 'USD')?.rate,
      ).toBe(1.09);
      expect(res.snapshot.fxRates).toEqual(initialSnap.fxRates);

      for (const cur of ['USD', 'EUR', 'GBP', 'CAD'] as const) {
        const nw = computeNetWorthForMonth(
          '2026-11',
          res.snapshot.accounts,
          res.snapshot.balanceSnapshots,
          cur,
          res.snapshot.fxRates,
        );
        expect(Number.isFinite(nw.total)).toBe(true);
      }
    }

    // Exact boundary values 1e-6 and 1e6 succeed cleanly with finite inverse
    const minOk = client.updateFxRate('EUR', 'USD', 1e-6);
    expect(minOk.toast).toContain('Updated FX rate');
    expect(
      minOk.snapshot.fxRates.find((r) => r.fromCurrency === 'EUR' && r.toCurrency === 'USD')?.rate,
    ).toBe(1e-6);
    expect(
      minOk.snapshot.fxRates.find((r) => r.fromCurrency === 'USD' && r.toCurrency === 'EUR')?.rate,
    ).toBe(1e6);

    const maxOk = client.updateFxRate('EUR', 'USD', 1e6);
    expect(maxOk.toast).toContain('Updated FX rate');
    expect(
      maxOk.snapshot.fxRates.find((r) => r.fromCurrency === 'EUR' && r.toCurrency === 'USD')?.rate,
    ).toBe(1e6);
    expect(
      maxOk.snapshot.fxRates.find((r) => r.fromCurrency === 'USD' && r.toCurrency === 'EUR')?.rate,
    ).toBe(1e-6);
  });

  it('rejects out-of-bounds Life Event valuations (> 1e12) without state mutation and accepts decimal valuations', () => {
    const client = new MockApiClient();
    const before = client.getSnapshot();

    for (const payload of [
      { assetName: 'Overflow Asset', assetValue: 1.5e308 },
      { assetName: 'Too Large Asset', assetValue: 1_000_000_000_001 },
      { loanName: 'Too Large Loan', loanValue: 2e12 },
    ]) {
      const res = client.addLifeEvent({
        title: 'Extreme Valuation Event',
        eventDate: '2026-11-24',
        eventType: 'other',
        currency: 'USD',
        notes: 'should reject',
        ...payload,
      });
      expect(res.toast).toContain('1,000,000,000,000');
      expect(res.snapshot.lifeEvents).toHaveLength(before.lifeEvents.length);
      expect(res.snapshot.accounts).toHaveLength(before.accounts.length);
      expect(res.snapshot.balanceSnapshots).toHaveLength(before.balanceSnapshots.length);
      expect(res.snapshot.memoryRules).toHaveLength(before.memoryRules.length);
    }

    // Decimal valuations persist accurately
    const decRes = client.addLifeEvent({
      title: 'Decimal EV Purchase',
      eventDate: '2026-11-24',
      eventType: 'vehicle',
      currency: 'USD',
      assetName: 'Rivian Decimal',
      assetValue: 72000.5,
      loanName: 'Decimal Auto Loan',
      loanValue: 45000.25,
      notes: 'decimal check',
    });
    expect(decRes.toast).toContain('Decimal EV Purchase');
    const nwAfter = computeNetWorthForMonth(
      '2026-11',
      decRes.snapshot.accounts,
      decRes.snapshot.balanceSnapshots,
      'USD',
      decRes.snapshot.fxRates,
    );
    expect(nwAfter.total).toBeCloseTo(720166 + (72000.5 - 45000.25), 2);
  });

  it('upserts memory rules case-insensitively in addMemoryRule to prevent conflicting active duplicates', () => {
    const client = new MockApiClient();
    const beforeCount = client.getSnapshot().memoryRules.length;

    // Pause seeded Trader Joe's (mr-1) first to confirm upsert re-activates it
    client.toggleMemoryRule('mr-1');
    expect(client.getSnapshot().memoryRules.find((r) => r.id === 'mr-1')?.active).toBe(false);

    const upserted = client.addMemoryRule({
      ruleType: 'merchant_map',
      patternOrKey: "  trader joe's  ",
      description: "Classify trader joe's as Dining (Alex).",
      categoryId: 'cat-dining',
      memberIds: ['m-alex'],
      source: 'user_override',
    });

    expect(upserted.toast).toContain('Updated');
    expect(upserted.snapshot.memoryRules).toHaveLength(beforeCount);
    const matching = upserted.snapshot.memoryRules.filter(
      (r) => r.patternOrKey.toLowerCase() === "trader joe's",
    );
    expect(matching).toHaveLength(1);
    expect(matching[0].id).toBe('mr-1');
    expect(matching[0].active).toBe(true);
    expect(matching[0].categoryId).toBe('cat-dining');
    expect(matching[0].memberIds).toEqual(['m-alex']);
    assertUniqueIdsAcrossAllCollections(upserted.snapshot);
  });
});
