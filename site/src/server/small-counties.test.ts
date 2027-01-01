import assert from 'node:assert/strict';
import test from 'node:test';
import { sameAsSql } from '../__tests__/sql-cases.js';
import { wilsonInterval } from './analytics.js';
import { getMetricFromCounty } from './core-store.js';
import { buildCoreStoreFromTables } from './data-service.js';
import { exploreCsv, exploreData } from './explore.js';
import { buildFindings } from './findings.js';
import { withUnusual } from './mail-reasons.js';
import { adjustedRate, adjustedValue, fitTypical, isAdjustable, lowEnd, priorWeight, typicalCounty } from './small-counties.js';
import type { FindingDetail } from './types.js';
import { indexUnusual } from './unusual-numbers.js';

test('the answer tables and the site adjust a rate in the same way', () => {
  const weights = sameAsSql('prior_weight', ['places', 'parts', 'wholes', 'squares', 'spread'], ([a, b, c, d, e]) =>
    a === null ? null : priorWeight(a!, b!, c!, d!, e!),
  );
  const rates = sameAsSql('adjusted_rate', ['part', 'whole', 'typical_rate', 'typical_weight'], ([part, whole, rate, weight]) =>
    part === null || rate === null ? null : adjustedRate({ part: part!, whole: whole! }, { rate: rate!, weight: weight! }),
  );
  const ranges = sameAsSql('wilson_bound', ['part', 'whole', 'side'], ([part, whole, side]) => wilsonInterval(part!, whole!)?.[side === 1 ? 'high' : 'low'] ?? null);
  assert.ok(weights >= 5 && rates >= 8 && ranges >= 15, [weights, rates, ranges].join());
});

test('counts that are no part of a whole have no likely range, and no say in the typical rate', () => {
  const impossible = [[11, 10], [-1, 10], [0, 0], [1, 0], [5, -10], [Number.NaN, 10], [5, Number.NaN]] as const;
  for (const [part, whole] of impossible) assert.equal(wilsonInterval(part, whole), null, `${part} of ${whole}`);
  assert.equal(wilsonInterval(10, 10)!.rate, 1);

  const possible = Array.from({ length: 40 }, (_, i) => ({ part: i % 2 ? 5 : 15, whole: 100 }));
  const wrong = [{ part: 110, whole: 100 }, { part: -40, whole: 100 }, { part: 40, whole: 0 }, { part: 40, whole: -100 }, { part: Number.NaN, whole: 100 }];
  assert.deepEqual(fitTypical([...possible, ...wrong]), fitTypical(possible));
  assert.equal(fitTypical(Array.from({ length: 40 }, () => ({ part: 110, whole: 100 }))), null, 'nothing to fit');
});

test('the fit counts only counties with 30 cases or more, and needs 30 of those', () => {
  const alike = (n: number) => Array.from({ length: n }, (_, i) => ({ part: i % 2 ? 5 : 15, whole: 100 }));
  const fit = fitTypical(alike(40))!;
  assert.equal(fit.rate, 0.1);
  assert.ok(Math.abs(fit.weight - 52.601156069364166) < 1e-9, String(fit.weight));
  // Planted: 500 counties that rejected all 29 of their ballots would pull the typical rate to 79%.
  assert.deepEqual(fitTypical([...alike(40), ...Array.from({ length: 500 }, () => ({ part: 29, whole: 29 }))]), fit);
  assert.equal(fitTypical(alike(29)), null);
  assert.equal(fitTypical(Array.from({ length: 40 }, () => ({ part: 10, whole: 100 }))), null, 'no more spread than chance');
});

/** Three hundred counties near 1%, a large one that really rejects 20%, and a tiny one where 14 of 48 were rejected. */
const COUNTIES = [...Array.from({ length: 300 }, (_, i) => [10_000, i % 2 ? 100 : 140] as const), [10_000, 2_000] as const, [48, 14] as const];
const fipsOf = (i: number) => `17${String(2 * i + 1).padStart(3, '0')}`;
const [LARGE, TINY] = [fipsOf(300), fipsOf(301)];
const store = buildCoreStoreFromTables({
  dimStates: [{ State_Abbr: 'IL', state_fips: '17', state_full: 'Illinois', is_territory: false }],
  dimCounties: COUNTIES.map((_, i) => ({ county_fips_2022: fipsOf(i), State_Abbr: 'IL', county_name: `COUNTY ${i}` })),
  timeseries: COUNTIES.map(([returned, rejected], i) => ({
    Year: 2024, State_Abbr: 'IL', FIPSCode: `${fipsOf(i)}00000`, county_fips: fipsOf(i), regist_tot: 3 * returned, turnout_tot: 2 * returned,
    mail_ret: returned, mail_rej_tot: rejected, pollplace_ed_tot: 5, turnout_ed: returned,
  })),
  // The site works the rates out from the survey's rows, and shows one only where this table has one too.
  mart2: COUNTIES.map(([returned, rejected], i) => ({ Year: 2024, State_Abbr: 'IL', county_fips_2022: fipsOf(i), eavs_mail_ret: returned, eavs_mail_rej_tot: rejected, eavs_mail_rejection_rate: rejected / returned })),
  errataRows: [],
  ericTimeline: [],
});

test('a tiny county leads the raw ranking, and the large one with a high rate leads the adjusted one', () => {
  const ask = { measure: 'mail_rejection_rate', level: 'county', year: 2024 } as const;
  const [ranked, raw] = [exploreData(store, ask), exploreData(store, { ...ask, sortBy: 'raw' })];
  assert.deepEqual([ranked.rows[0]!.id, raw.rows[0]!.id], [LARGE, TINY]);
  const tiny = ranked.rows.find((r) => r.id === TINY)!;
  // The official number is untouched in both rankings, next to the estimate.
  assert.deepEqual([tiny.value, tiny.numerator, tiny.denominator, tiny.formattedValue], [14 / 48, 14, 48, '29.2%']);
  assert.ok(tiny.adjusted! < 0.12 && tiny.adjusted! > 0.08, String(tiny.adjusted));
  assert.equal(tiny.formattedRange, '18.24% – 43.18%');
  const large = ranked.rows[0]!;
  assert.ok(Math.abs(large.adjusted! - large.value!) < 0.002, 'a large county hardly moves');
  assert.match(ranked.adjustment!.cases, /mail ballots/);

  // A filter changes which rows show, and never an adjusted rate.
  assert.equal(exploreData(store, { ...ask, q: TINY }).rows[0]!.adjusted, tiny.adjusted);
  // One state has nothing to be adjusted toward, and neither has a count of voters for each polling place.
  assert.deepEqual(exploreData(store, { ...ask, level: 'state' }).rows.map((r) => r.adjusted), [null]);
  const voters = exploreData(store, { ...ask, measure: 'voters_per_polling_place' });
  assert.deepEqual([voters.adjustment, voters.rows[0]!.adjusted, isAdjustable('voters_per_polling_place')], [null, null, false]);

  const lines = exploreCsv(store, ask).csv.trim().split('\n');
  const cells = Object.fromEntries(lines[0]!.split(',').map((name, i) => [name, lines[1]!.split(',').at(i - lines[0]!.split(',').length)]));
  assert.equal(Number(cells.adjusted_for_county_size), large.adjusted);
  assert.deepEqual([cells.numerator, cells.denominator], ['2000', '10000']);
  assert.doesNotMatch(exploreCsv(store, { ...ask, level: 'state' }).csv, /adjusted_for_county_size/);
});

test('the low end of an adjusted rate clears a limit only with enough cases behind it', () => {
  const typical = typicalCounty(store, 'mail_rejection_rate', 2024)!;
  const low = (fips: string) => lowEnd(getMetricFromCounty(store.countyYearMap.get(`2024:${fips}`)!, 'mail_rejection_rate'), 'mail_rejection_rate', typical)!;
  assert.ok(low(LARGE) > 0.18, String(low(LARGE)));
  assert.ok(low(TINY) < 0.1, `${low(TINY)}: 29% of 48 ballots is no reason to call 10% exceeded`);

  // A rate per 1,000 comes back per 1,000, and a missing one has neither an estimate nor a low end.
  const metric = { value: 20, numerator: 2000, denominator: 100_000, coverage: 1, missing: null };
  const at = { rate: 0.02, weight: 100 };
  assert.ok(Math.abs(adjustedValue(metric, 'provisional_rejection_per_1k', at)! - 20) < 1e-9);
  assert.ok(lowEnd(metric, 'provisional_rejection_per_1k', at)! > 19);
  const none = { ...metric, value: null };
  assert.deepEqual([adjustedValue(none, 'provisional_rejection_per_1k', at), lowEnd(none, 'provisional_rejection_per_1k', at)], [null, null]);
  // Without a fit, the county's own cases decide alone.
  assert.equal(lowEnd(metric, 'provisional_rejection_per_1k', null), wilsonInterval(2000, 100_000)!.low * 1000);
});

/** The place findings of a store where forty similar counties reject 1% to 3.7%, and one that stands out rejects 3.8%. */
function placeFindings(ballots: number, unusual: Array<Record<string, unknown>> = []) {
  const counties = [...Array.from({ length: 40 }, (_, i) => [10_000, Math.round(10_000 * (0.01 + 0.0007 * i))] as const), [ballots, 0.038 * ballots] as const];
  const rows = [2022, 2024].flatMap((year) =>
    counties.map(([returned, now], i) => {
      const rejected = year === 2024 ? now : Math.round(0.01 * returned);
      const stands = i === 40;
      return {
        survey: { Year: year, State_Abbr: 'IL', eavs_row_id: `${year}|IL|${i}`, FIPSCode: `${fipsOf(i)}00000`, county_fips: fipsOf(i), regist_tot: stands ? 74_000 : 30_000, turnout_tot: stands ? 72_000 : 20_000, mail_ret: returned, mail_rej_tot: rejected, ...(stands && { mail_rej_late: Math.round(rejected * 0.6), mail_rej_noreqdoc: Math.round(rejected * 0.4) }) },
        // Slow mail and the state's own file agree that the county stands out.
        table: { Year: year, State_Abbr: 'IL', county_fips_2022: fipsOf(i), eavs_mail_ret: returned, eavs_mail_rej_tot: rejected, eavs_mail_rejection_rate: rejected / returned, usps_spm_on_time_pct: stands ? 80 : 95, state_admin_mail_rejection_rate: stands ? 0.05 : null },
      };
    }),
  );
  const found = buildFindings(
    buildCoreStoreFromTables({
      dimStates: [{ State_Abbr: 'IL', state_fips: '17', state_full: 'Illinois', is_territory: false }],
      dimCounties: counties.map((_, i) => ({ county_fips_2022: fipsOf(i), State_Abbr: 'IL', county_name: `COUNTY ${i}` })),
      timeseries: rows.map((r) => r.survey),
      mart2: rows.map((r) => r.table),
      mart3: rows.map(({ survey: s }) => ({ Year: s.Year, State_Abbr: 'IL', county_fips_2022: s.county_fips, eavs_regist_tot: s.regist_tot })),
      mailReasonRows: withUnusual(rows.filter((r) => r.survey.Year === 2024).map((r) => r.survey), unusual),
      errataRows: [],
      ericTimeline: [],
    }),
    indexUnusual(unusual),
  );
  return found.filter((f) => f.kind === 'place');
}
const mailFindings = (ballots: number) => placeFindings(ballots).map((f) => `${f.id}: ${f.technicalStat}`);

test('a county that chance could put above its peers is no finding, and the same rate with ten times the ballots is one', () => {
  assert.deepEqual(mailFindings(7_000), []);
  const [found, ...more] = mailFindings(70_000);
  assert.deepEqual(more, []);
  assert.match(found!, /^mail-17081-2024: 2,660 of 70,000 returned mail ballots \(3\.80%.*\. Adjusted for county size: 3\.79%, and at least 3\.66%\. Nine in ten similar counties are below 3\.46%$/);
});

test('a finding never rests on a number that we call unusual, and says so where its main reason does', () => {
  const unusual = (question: string, number: number) => ({
    Year: 2024, level: 'office', eavs_row_id: '2024|IL|40', State_Abbr: 'IL', question, number, lowest_other: 0, highest_other: 2, other_surveys: 6, reason: 'far_from_other_surveys', evidence: '',
  });
  for (const [question, number] of [['mail_rej_tot', 2660], ['mail_ret', 70_000]] as const) assert.deepEqual(placeFindings(70_000, [unusual(question, number)]), [], question);

  const reasonsOf = (f: FindingDetail) => f.context.find((c) => c.id === 'reasons')!.plainSummary;
  const [sound] = placeFindings(70_000);
  assert.match(sound!.subtitle, /The most common reason the county gave: about 60 in every 100 rejected ballots arrived too late\.$/);
  assert.match(sound!.action.body, /send it back early/);
  assert.doesNotMatch(reasonsOf(sound!), /unusual/);
  const [doubted] = placeFindings(70_000, [unusual('mail_rej_late', 1596)]);
  assert.match(doubted!.subtitle, /We leave out the most common reason here, because a number behind it is unusual, not proven wrong\.$/);
  assert.doesNotMatch(doubted!.action.body, /early|too late/);
  assert.match(reasonsOf(doubted!), /That 1,596 arrived too late is unusual, not proven wrong: the county had 0 to 2 in 6 other surveys with a number\.$/);
});
