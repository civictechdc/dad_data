import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { MIN_TOWN_BASE } from './core-store.js';
import { buildCoreStoreFromTables } from './data-service.js';
import { assertPlainEnglishEssayCopy, buildAct1MailEssay } from './mail-essay-act1.js';
import { nationalMailComparison } from './national-mail-comparison.js';
import { indexRepeats, MIN_REPEATS } from './repeat-ballots.js';
import { buildTopicMailEssayInput } from './topic-essays.js';
import { MailEssayAct1 } from '../client/components/MailVoterRollEssay.js';

interface CountySeed {
  state: string;
  stateFull: string;
  fips: string;
  name: string;
  ret: number;
  rej: number;
}

function makeRows(seeds: readonly CountySeed[]) {
  const states = new Map<string, string>();
  for (const s of seeds) states.set(s.state, s.stateFull);
  const store = buildCoreStoreFromTables({
    dimStates: [...states.entries()].map(([State_Abbr, state_full]) => ({ State_Abbr, state_full })),
    timeseries: seeds.map((s) => ({
      eavs_row_id: `2024|${s.state}|${s.fips}00000|${s.name}|1`,
      Year: 2024,
      State_Abbr: s.state,
      FIPSCode: `${s.fips}00000`,
      county_fips: s.fips,
      Jurisdiction_Name: s.name,
      regist_tot: Math.max(1000, s.ret * 2),
      turnout_tot: Math.max(500, s.ret),
      mail_ret: s.ret,
      mail_count: Math.max(0, s.ret - s.rej),
      mail_rej_tot: s.rej,
    })),
    mart2: seeds.map((s) => ({
      Year: 2024,
      State_Abbr: s.state,
      county_fips_2022: s.fips,
      eavs_mail_ret: s.ret,
      eavs_mail_rej_tot: s.rej,
      eavs_mail_rejection_rate: s.ret > 0 ? s.rej / s.ret : null,
    })),
    errataRows: [],
    ericTimeline: [],
  });
  return { store, rows: store.countiesByYear.get(2024) ?? [] };
}

test('Planted negative controls: D === R (0/0), remaining < MIN_TOWN_BASE, repeats > numerator, and repeats < MIN_REPEATS fail closed', () => {
  const rules = new Map<string, boolean>([['NC', false], ['FL', true]]);

  // 1. D === R (0/0 = NaN): remaining = 0 < MIN_TOWN_BASE -> rateWithoutRepeats must be null, never NaN or fallback.
  const allRepeats = makeRows([
    { state: 'NC', stateFull: 'North Carolina', fips: '37183', name: 'WAKE', ret: 1000, rej: 20 },
    { state: 'FL', stateFull: 'Florida', fips: '12011', name: 'BROWARD', ret: 20, rej: 20 },
  ]);
  const zeroDen = nationalMailComparison(2024, allRepeats.rows, rules, new Set(), (c) => (c.fips === '12011' ? 20 : 0));
  assert.ok(zeroDen);
  assert.equal(zeroDen.withFix.rateWithoutRepeats, null, 'D === R must fail closed to null, never NaN or paired.rate');
  const zeroDenModel = buildAct1MailEssay({ counties: [], ncRaceRows: [], nationalNoCureSummary: zeroDen });
  assert.equal(zeroDenModel.showsAdjustedRejectionRates, false);
  assert.doesNotMatch(zeroDenModel.leadInsight, /NaN|Infinity|another ballot/);

  // 2. 0 < remaining < MIN_TOWN_BASE fails closed; exact MIN_TOWN_BASE boundary succeeds cleanly.
  const belowFloor = makeRows([
    { state: 'NC', stateFull: 'North Carolina', fips: '37183', name: 'WAKE', ret: 1000, rej: 20 },
    { state: 'FL', stateFull: 'Florida', fips: '12011', name: 'BROWARD', ret: MIN_TOWN_BASE + 19, rej: 20 },
  ]);
  const belowCmp = nationalMailComparison(2024, belowFloor.rows, rules, new Set(), (c) => (c.fips === '12011' ? 20 : 0));
  assert.ok(belowCmp);
  assert.equal(belowCmp.withFix.rateWithoutRepeats, null, 'remaining = MIN_TOWN_BASE - 1 must fail closed');

  const atFloor = makeRows([
    { state: 'NC', stateFull: 'North Carolina', fips: '37183', name: 'WAKE', ret: 1000, rej: 20 },
    { state: 'FL', stateFull: 'Florida', fips: '12011', name: 'BROWARD', ret: MIN_TOWN_BASE + 20, rej: 20 },
  ]);
  const atFloorCmp = nationalMailComparison(2024, atFloor.rows, rules, new Set(), (c) => (c.fips === '12011' ? 20 : 0));
  assert.ok(atFloorCmp);
  assert.equal(atFloorCmp.withFix.rateWithoutRepeats, 0, 'remaining === MIN_TOWN_BASE with N === R yields exact 0');

  // 3. Invalid per-county repeats (> numerator, negative, NaN, Infinity) are rejected and counted as missing.
  const standard = makeRows([
    { state: 'NC', stateFull: 'North Carolina', fips: '37183', name: 'WAKE', ret: 1000, rej: 20 },
    { state: 'FL', stateFull: 'Florida', fips: '12011', name: 'BROWARD', ret: 2000, rej: 20 },
  ]);
  for (const bad of [25, -5, Number.NaN, Number.POSITIVE_INFINITY]) {
    const cmp = nationalMailComparison(2024, standard.rows, rules, new Set(), (c) => (c.fips === '12011' ? bad : 0));
    assert.ok(cmp);
    assert.equal(cmp.withFix.repeats, 0, `invalid repeat ${String(bad)} must not be summed`);
    assert.equal(cmp.withFix.missingRepeats, 1);
    assert.equal(cmp.withFix.missingRepeatReturned, 2000);
    assert.equal(cmp.withFix.rateWithoutRepeats, cmp.withFix.rate);
    assert.equal(buildAct1MailEssay({ counties: [], ncRaceRows: [], nationalNoCureSummary: cmp }).showsAdjustedRejectionRates, false);
  }

  // 4. 0 < repeats < MIN_REPEATS fails closed so 1 tiny repeat crossing a .05% rounding boundary never triggers adjusted copy.
  const tinyBoundary = makeRows([
    { state: 'NC', stateFull: 'North Carolina', fips: '37183', name: 'WAKE', ret: 100_000, rej: 2000 },
    { state: 'FL', stateFull: 'Florida', fips: '12011', name: 'BROWARD', ret: 100_000, rej: 1051 },
  ]);
  const oneRepeat = nationalMailComparison(2024, tinyBoundary.rows, rules, new Set(), (c) => (c.fips === '12011' ? 1 : 0));
  assert.ok(oneRepeat);
  assert.equal(oneRepeat.withFix.repeats, 1);
  assert.equal(oneRepeat.withFix.rateWithoutRepeats, null);
  const oneModel = buildAct1MailEssay({ counties: [], ncRaceRows: [], nationalNoCureSummary: oneRepeat });
  assert.equal(oneModel.showsAdjustedRejectionRates, false);
  assert.doesNotMatch(oneModel.leadInsight, /another ballot/);

  const tenRepeats = nationalMailComparison(2024, tinyBoundary.rows, rules, new Set(), (c) => (c.fips === '12011' ? MIN_REPEATS - 1 : 0));
  assert.ok(tenRepeats);
  assert.equal(tenRepeats.withFix.rateWithoutRepeats, null);

  const elevenRepeats = nationalMailComparison(2024, tinyBoundary.rows, rules, new Set(), (c) => (c.fips === '12011' ? MIN_REPEATS : 0));
  assert.ok(elevenRepeats);
  assert.equal(elevenRepeats.withFix.rateWithoutRepeats, (1051 - MIN_REPEATS) / (100_000 - MIN_REPEATS));
});

test('Zero adjusted rates never divide by zero: 0/0 preserves "That is a small difference." and x/0 omits it', () => {
  const rules = new Map<string, boolean>([['NC', false], ['FL', true]]);
  const { rows } = makeRows([
    { state: 'NC', stateFull: 'North Carolina', fips: '37183', name: 'WAKE', ret: 1000, rej: 20 },
    { state: 'FL', stateFull: 'Florida', fips: '12011', name: 'BROWARD', ret: 4000, rej: 40 },
  ]);

  // Both groups drop to 0.0 -> ratio = 1 -> "That is a small difference.", zero NaN/Infinity.
  const bothZero = nationalMailComparison(2024, rows, rules, new Set(), (c) => (c.fips === '37183' ? 20 : 40));
  assert.ok(bothZero);
  assert.equal(bothZero.withoutFix.rateWithoutRepeats, 0);
  assert.equal(bothZero.withFix.rateWithoutRepeats, 0);
  const bothModel = buildAct1MailEssay({ counties: [], ncRaceRows: [], nationalNoCureSummary: bothZero });
  assert.equal(bothModel.showsAdjustedRejectionRates, true);
  assert.match(bothModel.leadInsight, /Without the ones that offices reported, it was 0\.0 and 0\.0\. That is a small difference\.$/);
  assert.doesNotMatch(bothModel.leadInsight, /NaN|Infinity/);
  assertPlainEnglishEssayCopy(bothModel.leadInsight);

  // Only cure group drops to 0.0 -> x / 0 guarded to null -> NOT a small difference, zero Infinity.
  const cureZero = nationalMailComparison(2024, rows, rules, new Set(), (c) => (c.fips === '12011' ? 40 : 0));
  assert.ok(cureZero);
  assert.equal(cureZero.withFix.rateWithoutRepeats, 0);
  const cureZeroModel = buildAct1MailEssay({ counties: [], ncRaceRows: [], nationalNoCureSummary: cureZero });
  assert.match(cureZeroModel.leadInsight, /Without the ones that offices reported, it was 2\.0 and 0\.0\.$/);
  assert.doesNotMatch(cureZeroModel.leadInsight, /That is a small difference|NaN|Infinity/);
});

test('MailEssayAct1 discloses removed repeat counts, asymmetric missing repeats, and never mislabels D.C. as a state', () => {
  const { rows } = makeRows([
    { state: 'NC', stateFull: 'North Carolina', fips: '37183', name: 'WAKE', ret: 1000, rej: 30 },
    { state: 'DC', stateFull: 'District of Columbia', fips: '11001', name: 'DISTRICT OF COLUMBIA', ret: 1000, rej: 10 },
    { state: 'FL', stateFull: 'Florida', fips: '12011', name: 'BROWARD', ret: 2000, rej: 40 },
    { state: 'FL', stateFull: 'Florida', fips: '12086', name: 'MIAMI-DADE', ret: 2000, rej: 0 },
  ]);
  const rules = new Map<string, boolean>([['NC', false], ['DC', false], ['FL', true]]);
  // NC reports 20 repeats; DC has rejections > 0 with null repeats (50% of no-fix returned ballots);
  // FL Broward reports 25 repeats; FL Miami-Dade has 0 rejections and null repeats (must NOT count as missing!).
  const cmp = nationalMailComparison(2024, rows, rules, new Set(), (c) =>
    c.fips === '37183' ? 20 : c.fips === '12011' ? 25 : null);
  assert.ok(cmp);
  assert.deepEqual(cmp.withoutFix.stateAbbrs, ['DC', 'NC']);
  assert.equal(cmp.withoutFix.repeats, 20);
  assert.equal(cmp.withoutFix.missingRepeats, 1);
  assert.equal(cmp.withoutFix.missingRepeatReturned, 1000);
  assert.equal(cmp.withoutFix.missingRepeatReturnedShare, 0.5);
  assert.equal(cmp.withFix.repeats, 25);
  assert.equal(cmp.withFix.missingRepeats, 0, '0-rejection county with null repeats must not count as missing');

  const input = { counties: [], ncRaceRows: [], nationalNoCureSummary: cmp };
  const model = buildAct1MailEssay(input);
  assert.match(model.leadInsight, /in the 1 state and D\.C\. without a rule letting voters fix a ballot problem/);
  assert.doesNotMatch(model.leadInsight, /in the 2 states without a rule/);
  assertPlainEnglishEssayCopy(model.leadInsight);

  const html = renderToStaticMarkup(React.createElement(MemoryRouter, null, React.createElement(MailEssayAct1, { input })));
  assert.match(html, /The adjusted rates remove only second ballots that offices reported: 20 in states without a rule to fix problems and 25 in states with one\./);
  assert.match(html, /Repeat counts were missing for 1 county with rejected ballots \(50\.0% of returned ballots\) in states without a rule and 0 counties in states with one\./);

  // D.C.-only withoutFix never renders "the D.C." or "1 state".
  const dcOnly = makeRows([
    { state: 'DC', stateFull: 'District of Columbia', fips: '11001', name: 'DISTRICT OF COLUMBIA', ret: 1000, rej: 20 },
    { state: 'FL', stateFull: 'Florida', fips: '12011', name: 'BROWARD', ret: 2000, rej: 20 },
  ]);
  const dcCmp = nationalMailComparison(2024, dcOnly.rows, new Map([['DC', false], ['FL', true]]), new Set(), () => 0);
  assert.ok(dcCmp);
  const dcModel = buildAct1MailEssay({ counties: [], ncRaceRows: [], nationalNoCureSummary: dcCmp });
  assert.match(dcModel.leadInsight, /returned mail ballots in D\.C\. without a rule/);
  assert.doesNotMatch(dcModel.leadInsight, /in the D\.C\.|1 state without a rule/);
  // When adjusted rates match as-filed rates, the disclosure line is omitted.
  const dcHtml = renderToStaticMarkup(React.createElement(MemoryRouter, null,
    React.createElement(MailEssayAct1, { input: { counties: [], ncRaceRows: [], nationalNoCureSummary: dcCmp } })));
  assert.doesNotMatch(dcHtml, /The adjusted rates remove only second ballots/);
});

test('State-total corrections blank on mail_rej_othcounted fails closed in buildTopicMailEssayInput', async () => {
  const { store } = makeRows([
    { state: 'NC', stateFull: 'North Carolina', fips: '37183', name: 'WAKE', ret: 1000, rej: 20 },
    { state: 'FL', stateFull: 'Florida', fips: '12011', name: 'BROWARD', ret: 4000, rej: 40 },
  ]);
  const loader = (async (table: string) =>
    table === 'law-in-force-elections'
      ? [
          { Year: 2024, State_Abbr: 'NC', mail_cure: 'no_notice', mail_receipt_deadline: 'election_day' },
          { Year: 2024, State_Abbr: 'FL', mail_cure: 'notice_and_cure', mail_receipt_deadline: 'postmark_grace' },
        ]
      : []) as Parameters<typeof buildTopicMailEssayInput>[1];
  const blankedRepeats = indexRepeats(
    [{ eavs_row_id: '2024|FL|1201100000|BROWARD|1', mail_rej_othcounted: 20 }],
    [{ action: 'blank', level: 'state_total', Year: '2024', State_Abbr: 'FL', canonical_geo_id: 'FL', columns: 'mail_rej_othcounted' }],
  );
  const input = await buildTopicMailEssayInput(store, loader, async () => [], async () => blankedRepeats);
  assert.ok(input?.nationalNoCureSummary);
  assert.equal(input.nationalNoCureSummary.withFix.repeats, 0);
  assert.equal(input.nationalNoCureSummary.withFix.missingRepeats, 1);
  assert.equal(buildAct1MailEssay(input).showsAdjustedRejectionRates, false);
});
