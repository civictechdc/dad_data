// Rejected mail ballots of voters whose other ballot was accepted, and what the pages say about them.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { classifyVsPeers } from './analytics.js';
import { readCounts, type Office } from './offices.js';
import { standsOutIn } from './place-words.js';
import {
  REPEATS_LEFT_OUT,
  formatRateDrop,
  formatStatesHighByRepeats,
  indexRepeats,
  noteRepeats,
  repeatsIn,
  sayRepeats,
  withoutRepeats,
} from './repeat-ballots.js';
import type { StateMeasureCompare } from './types.js';
import { notInSummary } from './unusual-numbers.js';

const office = (surveyRow: string, returned: number, rejected: number, over: Partial<Office> = {}) =>
  ({
    ...readCounts({ mail_ret: returned, mail_rej_tot: rejected }),
    year: 2024,
    stateAbbr: 'MI',
    countyFips: '26001',
    surveyRow,
    held: new Set(),
    heldInCounty: new Set(),
    heldInState: new Set(),
    rejected: new Set(),
    zeros: new Set(),
    size: returned,
    ...over,
  }) as unknown as Office;

const surveyRow = (id: string, repeats: number | null | undefined, over: Record<string, unknown> = {}) => ({
  Year: 2024,
  eavs_row_id: id,
  State_Abbr: 'MI',
  FIPSCode: '2600100000',
  Jurisdiction_Name: `OFFICE ${id}`,
  mail_rej_othcounted: repeats,
  ...over,
});

/** A place that rejected 300 of 10,000 mail ballots. */
const rate = (over: Partial<StateMeasureCompare> = {}) =>
  ({
    key: 'mail_rejection_rate',
    label: 'Mail ballots rejected',
    unit: 'percent',
    status: 'higher',
    plainSentence: 'About 3 in every 100 were rejected.',
    value: 0.03,
    numerator: 300,
    denominator: 10_000,
    ...over,
  }) as StateMeasureCompare;

/** Compared with ten places that reject between 0.5 and 1.4 in 100. */
const compare = (v: number) => classifyVsPeers(v, Array.from({ length: 10 }, (_, i) => 0.005 + 0.001 * i));

test('a rate that is high only by such ballots says so, and the opening does not rest on it', () => {
  const said = sayRepeats(rate(), 200, compare);
  assert.equal(
    said.plainSentence,
    'About 3 in every 100 were rejected. Of these 300 rejected ballots, 200 were from voters who already had another ballot accepted. Without those, about 1 in every 100 were rejected.',
  );
  assert.equal(said.onlyByRepeats, true);
  assert.deepEqual([said.value, said.numerator, said.status], [0.03, 300, 'higher'], 'the number stays as the office gave it');
  assert.equal(standsOutIn('Test County', 2024, 'similar counties', [said], new Set()), '');
  assert.equal(notInSummary([said], new Set()), REPEATS_LEFT_OUT);
  assert.ok(!notInSummary([said], new Set([said.key])).includes(REPEATS_LEFT_OUT), 'a doubtful number is already explained');
  // An unusual-flagged measure fails closed untouched (preserving trailing "See why." link and Rule 3 honesty).
  const unusualRate = rate({
    usesUnusual: true,
    status: 'no_comparison',
    plainSentence: 'About 3 in every 100 were rejected. Based on an unusual reported count. See why.',
  });
  const unusualSaid = sayRepeats(unusualRate, 200, compare);
  assert.equal(unusualSaid, unusualRate);
  assert.ok(unusualSaid.plainSentence.endsWith(' See why.'));
  assert.equal(unusualSaid.onlyByRepeats, undefined);
  assert.equal(notInSummary([unusualSaid], new Set()), '');
});

test('a rate that is high without them too keeps its place in the opening', () => {
  const said = sayRepeats(rate(), 100, compare);
  assert.match(said.plainSentence, /100 were from voters .* Without those, about 2 in every 100 were rejected\.$/);
  assert.equal(said.onlyByRepeats, undefined);
  assert.match(standsOutIn('Test County', 2024, 'similar counties', [said], new Set()), /rejected/);
  assert.equal(notInSummary([said], new Set()), '');
});

test('a table names the rate without such ballots, and how that one compares', () => {
  let compareCalls = 0;
  const trackedCompare = (v: number) => {
    compareCalls += 1;
    return compare(v);
  };
  assert.equal(
    noteRepeats(rate(), 200, trackedCompare),
    'Without 200 ballots from voters who already had another ballot accepted: 1.02%, typical',
  );
  assert.equal(compareCalls, 2, 'withoutRepeats reuses cmpWithout.label without re-comparing without.rate');
  assert.match(noteRepeats(rate(), 100, compare)!, /: 2\.02%, higher than most$/);
  assert.match(noteRepeats(rate(), 200, (v) => classifyVsPeers(v, []))!, /: 1\.02%$/, 'no comparison, no verdict');
  for (const repeats of [null, 0, 29]) assert.equal(noteRepeats(rate(), repeats, compare), null);
});

test('a rate that is not higher than most is never called high by them', () => {
  const low = sayRepeats(rate({ value: 0.001, numerator: 100, denominator: 100_000, status: 'lower' }), 60, compare);
  assert.match(low.plainSentence, /Of these 100 rejected ballots, 60 were from voters/);
  assert.equal(low.onlyByRepeats, undefined);
  assert.equal(notInSummary([low], new Set()), '');
});

test('it says nothing about a few such ballots, or where nobody counted them', () => {
  const m = rate();
  for (const repeats of [null, 0, 29]) assert.equal(sayRepeats(m, repeats, compare), m);
  const small = rate({ numerator: 12, denominator: 400 });
  assert.equal(sayRepeats(small, 10, compare), small);
});

test('Finding 1: repeatsIn fails closed on C9n > C9a instead of silently clamping', () => {
  const offices = [office('a', 5000, 200), office('b', 5000, 100)];
  const complete = indexRepeats([surveyRow('a', 150), surveyRow('b', 0), surveyRow('elsewhere', 900)]);
  assert.equal(repeatsIn(offices, 'state', 300, complete, 'MI', 2024), 150);
  assert.equal(repeatsIn(offices, 'state', 299, complete, 'MI', 2024), null);
  assert.equal(repeatsIn(offices, 'state', null, complete, 'MI', 2024), null);

  // Planted negative control: C9n (120) > C9a (100) must fail closed (null), never clamp to 100.
  const exceeds = indexRepeats([surveyRow('a', 0), surveyRow('b', 120)]);
  assert.equal(repeatsIn(offices, 'state', 300, exceeds, 'MI', 2024), null);

  // Live regression reproduction: Albany County, NY 2010 (mail_rej_othcounted = 445 > mail_rej_tot = 429).
  const albany = [office('2010|NY|36001', 4607, 429, { year: 2010, stateAbbr: 'NY', countyFips: '36001' })];
  const albanyIdx = indexRepeats([surveyRow('2010|NY|36001', 445, { Year: 2010, State_Abbr: 'NY', FIPSCode: '3600100000' })]);
  assert.equal(repeatsIn(albany, 'county', 429, albanyIdx, '36001', 2010), null);

  // Positive C9n on an office with 0 rejected ballots also fails closed.
  const zeroRejBad = [office('a', 5000, 200), office('z', 1000, 0)];
  const zeroRejIdx = indexRepeats([surveyRow('a', 100), surveyRow('z', 5)]);
  assert.equal(repeatsIn(zeroRejBad, 'state', 200, zeroRejIdx, 'MI', 2024), null);
});

test('Finding 2: distinguishes genuine 0 from missing/-99, checks row/total blanks and unusual flags', () => {
  const offices = [office('a', 5000, 200, { countyFips: '26001' }), office('b', 5000, 100, { countyFips: '26003' })];

  // Missing / -99 on an office with mailRejected > 0 must NOT coerce to 0.
  assert.equal(repeatsIn(offices, 'state', 300, indexRepeats([surveyRow('a', 150), surveyRow('b', null)]), 'MI', 2024), null);
  assert.equal(repeatsIn(offices, 'state', 300, indexRepeats([surveyRow('a', 150), surveyRow('b', -99)]), 'MI', 2024), null);
  assert.equal(repeatsIn(offices, 'state', 300, indexRepeats([surveyRow('a', 150)]), 'MI', 2024), null);

  // Genuine 0 on office 'b' (with mailRejected > 0) succeeds.
  assert.equal(repeatsIn(offices, 'state', 300, indexRepeats([surveyRow('a', 150), surveyRow('b', 0)]), 'MI', 2024), 150);

  // Missing (-88) on an office with mailRejected === 0 is harmless (cannot have > 0 repeats).
  const withZero = [...offices, office('z', 1000, 0, { countyFips: '26005' })];
  assert.equal(
    repeatsIn(withZero, 'state', 300, indexRepeats([surveyRow('a', 150), surveyRow('b', 0), surveyRow('z', -88)]), 'MI', 2024),
    150,
  );

  // Row-level correction blank fails closed.
  const rowBlank = [{ Year: 2024, State_Abbr: 'MI', level: 'row', FIPSCode: '2600100000', Jurisdiction_Name: 'OFFICE b', action: 'blank', columns: 'mail_rej_othcounted' }];
  assert.equal(repeatsIn(offices, 'state', 300, indexRepeats([surveyRow('a', 150), surveyRow('b', 0)], rowBlank), 'MI', 2024), null);

  // Total-level correction blanks (`state_total` and `county_total`) fail closed.
  const stateBlank = [{ Year: 2024, State_Abbr: 'MI', level: 'state_total', canonical_geo_id: 'MI', action: 'blank', columns: 'mail_rej_othcounted' }];
  assert.equal(repeatsIn(offices, 'state', 300, indexRepeats([surveyRow('a', 150), surveyRow('b', 0)], stateBlank), 'MI', 2024), null);

  const countyBlank = [{ Year: 2024, State_Abbr: 'MI', level: 'county_total', canonical_geo_id: '26003', action: 'blank', columns: 'mail_rej_othcounted' }];
  assert.equal(repeatsIn(offices, 'state', 300, indexRepeats([surveyRow('a', 150), surveyRow('b', 0)], countyBlank), 'MI', 2024), null);
  assert.equal(repeatsIn([offices[1]!], 'county', 100, indexRepeats([surveyRow('b', 50)], countyBlank), '26003', 2024), null);

  // Unusual mail_rej_othcounted (office-level and state-level exact match) fails closed.
  const officeUnusual = [{ Year: 2024, level: 'office', eavs_row_id: 'a', State_Abbr: 'MI', question: 'mail_rej_othcounted', number: 150 }];
  assert.equal(repeatsIn(offices, 'state', 300, indexRepeats([surveyRow('a', 150), surveyRow('b', 0)], [], officeUnusual), 'MI', 2024), null);
  // Mismatched unusual value does NOT block.
  const staleUnusual = [{ Year: 2024, level: 'office', eavs_row_id: 'a', State_Abbr: 'MI', question: 'mail_rej_othcounted', number: 999 }];
  assert.equal(repeatsIn(offices, 'state', 300, indexRepeats([surveyRow('a', 150), surveyRow('b', 0)], [], staleUnusual), 'MI', 2024), 150);

  const stateUnusual = [{ Year: 2024, level: 'state', State_Abbr: 'MI', question: 'mail_rej_othcounted', number: 150 }];
  assert.equal(repeatsIn(offices, 'state', 300, indexRepeats([surveyRow('a', 150), surveyRow('b', 0)], [], stateUnusual), 'MI', 2024), null);
});

test('Finding 3: aligns rate bases (no factor-of-10 mismatch), handles 0%, and never mislabels lower as typical', () => {
  // 0.80% next to 2.5% stays on base 100 (never "about 8 in every 1,000, not 2.5").
  assert.equal(formatRateDrop(0.008, 0.025), 'about 0.8 in every 100, not 2.5');
  // 0% keeps the unit on the original rate (never "none, not 2.5").
  assert.equal(formatRateDrop(0, 0.025), 'none, not 2.5 in 100');
  // Very small rate (< 0.05%) keeps explicit units on both sides.
  assert.equal(formatRateDrop(0.0003, 0.025), 'about 3 in every 10,000, not 2.5 in 100');
  // Both >= 0.95% share base 100.
  assert.equal(formatRateDrop(0.01134, 0.03054), 'about 1.1 in every 100, not 3.1');

  // sayRepeats aligns < 0.95% next to 2.5% onto "in every 100", and handles 0% as "none".
  const subOnePct = sayRepeats(
    rate({ value: 0.025, numerator: 250, denominator: 10_000, plainSentence: 'About 2.5 in every 100 were rejected.' }),
    171,
    compare,
  );
  assert.match(subOnePct.plainSentence, /Without those, about 0\.8 in every 100 were rejected\.$/);
  const allRepeats = sayRepeats(
    rate({ value: 0.025, numerator: 250, denominator: 10_000, plainSentence: 'About 2.5 in every 100 were rejected.' }),
    250,
    compare,
  );
  assert.match(allRepeats.plainSentence, /Without those, none were rejected\.$/);

  // R2 Finding 2: when value < 0.95% was formatted per-100 next to peerMedian >= 0.95%, keep "without those" on base 100 (DC/ME 2024).
  const dcLike = sayRepeats(
    rate({
      value: 0.007,
      peerMedian: 0.011,
      numerator: 700,
      denominator: 100_000,
      status: 'typical',
      plainSentence: 'About 0.7 in every 100 returned mail ballots were rejected. The typical state: 1.1 in 100.',
    }),
    100,
    compare,
  );
  assert.match(dcLike.plainSentence, /Without those, about 0\.6 in every 100 were rejected\.$/);

  const meLike = sayRepeats(
    rate({
      value: 0.0024,
      peerMedian: 0.011,
      numerator: 240,
      denominator: 100_000,
      status: 'lower',
      plainSentence: 'About 0.2 in every 100 returned mail ballots were rejected. The typical state: 1.1 in 100.',
    }),
    95,
    compare,
  );
  assert.match(meLike.plainSentence, /Without those, about 0\.1 in every 100 were rejected\.$/);

  // Without a base-switching peerMedian, sub-0.95% stays on its native per-1,000 base.
  const nativePer1k = sayRepeats(
    rate({
      value: 0.007,
      peerMedian: null,
      numerator: 700,
      denominator: 100_000,
      status: 'no_comparison',
      plainSentence: 'About 7 in every 1,000 returned mail ballots were rejected.',
    }),
    100,
    compare,
  );
  assert.match(nativePer1k.plainSentence, /Without those, about 6 in every 1,000 were rejected\.$/);

  // R3-MAJOR: when plainSentence used per-1,000 and without.rate drops into [0.00005, 0.00095), stay on base 1,000
  // (never jump backwards to "about 0.1 in every 100"), while still emitting "none" for 0 and "fewer than 1 in every 10,000" below 0.00005.
  const per1kToSub1Per1k = sayRepeats(
    rate({
      value: 0.0055,
      peerMedian: 0.0053,
      numerator: 550,
      denominator: 100_000,
      status: 'typical',
      plainSentence: 'About 6 in every 1,000 returned mail ballots were rejected. The typical office in the state: 5 in 1,000.',
    }),
    490,
    compare,
  );
  assert.match(per1kToSub1Per1k.plainSentence, /Without those, about 0\.6 in every 1,000 were rejected\.$/);

  const per1kToZero = sayRepeats(
    rate({
      value: 0.0055,
      peerMedian: 0.0053,
      numerator: 550,
      denominator: 100_000,
      status: 'typical',
      plainSentence: 'About 6 in every 1,000 returned mail ballots were rejected. The typical office in the state: 5 in 1,000.',
    }),
    550,
    compare,
  );
  assert.match(per1kToZero.plainSentence, /Without those, none were rejected\.$/);

  const per1kToTiny = sayRepeats(
    rate({
      value: 0.0055,
      peerMedian: 0.0053,
      numerator: 550,
      denominator: 100_000,
      status: 'typical',
      plainSentence: 'About 6 in every 1,000 returned mail ballots were rejected. The typical office in the state: 5 in 1,000.',
    }),
    548,
    compare,
  );
  assert.match(per1kToTiny.plainSentence, /Without those, fewer than 1 in every 10,000 were rejected\.$/);

  // formatStatesHighByRepeats branches accurately on 'typical' vs 'lower' vs mixed.
  assert.equal(
    formatStatesHighByRepeats([{ name: 'Michigan', rate: 0.03054, without: 0.01134, status: 'typical' }]),
    'Some were from voters who already had another ballot accepted. Without those ballots, the share rejected would be typical in Michigan (about 1.1 in every 100, not 3.1).',
  );
  assert.equal(
    formatStatesHighByRepeats([{ name: 'Testia', rate: 0.025, without: 0, status: 'lower' }]),
    'Some were from voters who already had another ballot accepted. Without those ballots, the share rejected would be lower than most in Testia (none, not 2.5 in 100).',
  );
  assert.equal(
    formatStatesHighByRepeats([
      { name: 'Alpha', rate: 0.025, without: 0.008, status: 'typical' },
      { name: 'Beta', rate: 0.025, without: 0, status: 'lower' },
    ]),
    'Some were from voters who already had another ballot accepted. Without those ballots, the share rejected would not be higher than most in Alpha (about 0.8 in every 100, not 2.5) and Beta (none, not 2.5 in 100).',
  );
});

test('Finding 4: uses (N - R) / (D - R) denominator and guards D === R and small remaining base', () => {
  // Kent County DE 2024 math: N=531, D=5485, R=364 -> 167 / 5121 = 3.261% ("about 3.3 in every 100", NOT old 3.04% "about 3").
  const kent = withoutRepeats(531 / 5485, { numerator: 531, denominator: 5485 }, 364, compare);
  assert.ok(kent !== null);
  assert.ok(Math.abs(kent.rate - 167 / 5121) < 1e-12);
  const kentSaid = sayRepeats(
    rate({ value: 531 / 5485, numerator: 531, denominator: 5485, plainSentence: 'About 10 in every 100 were rejected.' }),
    364,
    compare,
  );
  assert.match(kentSaid.plainSentence, /Without those, about 3\.3 in every 100 were rejected\.$/);

  // D === R fails closed (null) instead of dividing by 0.
  assert.equal(withoutRepeats(1, { numerator: 100, denominator: 100 }, 100, compare), null);
  // D - R < MIN_TOWN_BASE (30) fails closed (null).
  assert.equal(withoutRepeats(25 / 40, { numerator: 25, denominator: 40 }, 20, compare), null);
  // R > N fails closed (null).
  assert.equal(withoutRepeats(0.03, { numerator: 100, denominator: 3000 }, 120, compare), null);
  // N === R with D - R >= MIN_TOWN_BASE yields exact 0.
  const exactZero = withoutRepeats(0.025, { numerator: 250, denominator: 10_000 }, 250, compare);
  assert.ok(exactZero !== null);
  assert.equal(exactZero.rate, 0);
  assert.equal(exactZero.status, 'lower');
  assert.equal(exactZero.label, 'Lower than most');
  assert.equal(exactZero.onlyByRepeats, true);
});

test('preserves genuine 0 repeat counts when mail_rej_tot is 0, while failing closed on missing/-88/-99/blanked', () => {
  const zeroOffice = [office('z1', 500, 0, { countyFips: '26001' })];
  const twoZeroOffices = [office('z1', 500, 0, { countyFips: '26001' }), office('z2', 500, 0, { countyFips: '26001' })];

  // Genuine filed 0 returns 0 (never blanked to null).
  assert.equal(repeatsIn(zeroOffice, 'county', 0, indexRepeats([surveyRow('z1', 0)]), '26001', 2024), 0);
  assert.equal(
    repeatsIn(twoZeroOffices, 'county', 0, indexRepeats([surveyRow('z1', 0), surveyRow('z2', 0)]), '26001', 2024),
    0,
  );

  // Missing / -99 / -88 / null / partial missing / empty offices fail closed (null).
  assert.equal(repeatsIn(zeroOffice, 'county', 0, indexRepeats([surveyRow('z1', -99)]), '26001', 2024), null);
  assert.equal(repeatsIn(zeroOffice, 'county', 0, indexRepeats([surveyRow('z1', -88)]), '26001', 2024), null);
  assert.equal(repeatsIn(zeroOffice, 'county', 0, indexRepeats([surveyRow('z1', null)]), '26001', 2024), null);
  assert.equal(repeatsIn(zeroOffice, 'county', 0, indexRepeats([]), '26001', 2024), null);
  assert.equal(
    repeatsIn(twoZeroOffices, 'county', 0, indexRepeats([surveyRow('z1', 0), surveyRow('z2', -99)]), '26001', 2024),
    null,
  );
  assert.equal(repeatsIn([], 'county', 0, indexRepeats([]), '26001', 2024), null);

  // Row blank, unusual flag, or positive repeats (> 0 rejected) still fail closed.
  const rowBlank = [{ Year: 2024, State_Abbr: 'MI', level: 'row', FIPSCode: '2600100000', Jurisdiction_Name: 'OFFICE z1', action: 'blank', columns: 'mail_rej_othcounted' }];
  assert.equal(repeatsIn(zeroOffice, 'county', 0, indexRepeats([surveyRow('z1', 0)], rowBlank), '26001', 2024), null);
  const unusualZero = [{ Year: 2024, level: 'office', eavs_row_id: 'z1', State_Abbr: 'MI', question: 'mail_rej_othcounted', number: 0 }];
  assert.equal(repeatsIn(zeroOffice, 'county', 0, indexRepeats([surveyRow('z1', 0)], [], unusualZero), '26001', 2024), null);
  assert.equal(repeatsIn(zeroOffice, 'county', 0, indexRepeats([surveyRow('z1', 3)]), '26001', 2024), null);

  // Narratives and table notes stay unaffected when numerator === 0 and repeats === 0.
  const zeroRate = rate({ value: 0, numerator: 0, denominator: 500, status: 'lower' });
  assert.equal(withoutRepeats(0, zeroRate, 0, compare), null);
  assert.equal(noteRepeats(zeroRate, 0, compare), null);
  assert.equal(sayRepeats(zeroRate, 0, compare), zeroRate);
});
