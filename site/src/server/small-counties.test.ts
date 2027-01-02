import assert from 'node:assert/strict';
import test from 'node:test';
import { sameAsSql } from '../__tests__/sql-cases.js';
import { wilsonInterval } from './analytics.js';
import { getMetricFromCounty } from './core-store.js';
import { buildCoreStoreFromTables } from './data-service.js';
import { exploreCsv, exploreData } from './explore.js';
import { buildFindings } from './findings.js';
import { mailDeliveryNote } from './findings-mail-notes.js';
import { mailReasonsByCounty, withUnusual } from './mail-reasons.js';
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
function placeFindings(
  ballots: number,
  unusual: Array<Record<string, unknown>> = [],
  standoutReasons?: (rejected: number) => Record<string, unknown>,
  tableExtra?: (index: number, year: number) => Record<string, unknown>,
) {
  const counties = [...Array.from({ length: 40 }, (_, i) => [10_000, Math.round(10_000 * (0.01 + 0.0007 * i))] as const), [ballots, 0.038 * ballots] as const];
  const rows = [2022, 2024].flatMap((year) =>
    counties.map(([returned, now], i) => {
      const rejected = year === 2024 ? now : Math.round(0.01 * returned);
      const stands = i === 40;
      const reasonCols = stands
        ? (standoutReasons ? standoutReasons(rejected) : { mail_rej_late: Math.round(rejected * 0.6), mail_rej_noreqdoc: Math.round(rejected * 0.4) })
        : {};
      return {
        survey: { Year: year, State_Abbr: 'IL', eavs_row_id: `${year}|IL|${i}`, FIPSCode: `${fipsOf(i)}00000`, county_fips: fipsOf(i), regist_tot: stands ? 74_000 : 30_000, turnout_tot: stands ? 72_000 : 20_000, mail_ret: returned, mail_rej_tot: rejected, ...reasonCols },
        // Slow mail and the state's own file agree that the county stands out.
        table: { Year: year, State_Abbr: 'IL', county_fips_2022: fipsOf(i), eavs_mail_ret: returned, eavs_mail_rej_tot: rejected, eavs_mail_rejection_rate: rejected / returned, usps_spm_on_time_pct: stands ? 80 : 95, state_admin_mail_rejection_rate: stands ? 0.05 : null, ...tableExtra?.(i, year) },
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
  const unusual = (question: string, number: number, over: Record<string, unknown> = {}) => ({
    Year: 2024, level: 'office', eavs_row_id: '2024|IL|40', State_Abbr: 'IL', question, number, lowest_other: 0, highest_other: 2, other_surveys: 6, reason: 'far_from_other_surveys', evidence: '', ...over,
  });
  for (const [question, number] of [['mail_rej_tot', 2660], ['mail_ret', 70_000]] as const) assert.deepEqual(placeFindings(70_000, [unusual(question, number)]), [], question);

  // Planted negative controls: unrelated metric on same county/year, or mail_rej_tot on another year or county, leave the 2024 finding intact.
  for (const control of [
    unusual('regist_tot', 74_000),
    unusual('turnout_tot', 72_000),
    unusual('mail_rej_tot', 700, { Year: 2022, eavs_row_id: '2022|IL|40' }),
    unusual('mail_rej_tot', 100, { eavs_row_id: '2024|IL|0' }),
  ]) {
    assert.deepEqual(placeFindings(70_000, [control]).map((f) => f.id), ['mail-17081-2024'], JSON.stringify(control));
  }

  const reasonsOf = (f: FindingDetail) => f.context.find((c) => c.id === 'reasons')!.plainSummary;
  const [sound] = placeFindings(70_000);
  assert.match(sound!.subtitle, /The most common reason the county gave: about 60 in every 100 rejected ballots arrived too late\.$/);
  assert.match(sound!.action.body, /send it back early/);
  assert.doesNotMatch(reasonsOf(sound!), /unusual/);
  const [doubted] = placeFindings(70_000, [unusual('mail_rej_late', 1596)]);
  assert.match(doubted!.subtitle, /We leave out the most common reason here, because a number behind it is unusual, not proven wrong\.$/);
  assert.doesNotMatch(doubted!.action.body, /early|too late|fill in every ID/);
  assert.match(reasonsOf(doubted!), /That 1,596 arrived too late is unusual, not proven wrong: the county had 0 to 2 in 6 other surveys with a number\.$/);

  // Catch-all at top ("other" 50%) + unusual #1 specific reason ("late" 30%) must NOT crown #2 specific ("no-document" 20%) as most common single reason.
  const catchAll = (rejected: number) => ({
    mail_rej_oth1: Math.round(rejected * 0.5),
    mail_rej_oth1_str: 'Other',
    mail_rej_late: Math.round(rejected * 0.3),
    mail_rej_noreqdoc: Math.round(rejected * 0.2),
  });
  const [catchAllClean] = placeFindings(70_000, [], catchAll);
  assert.match(catchAllClean!.subtitle, /The most common single reason: about 30 in every 100 arrived too late\.$/);
  assert.match(catchAllClean!.action.body, /send it back early/);
  const [catchAllDoubted] = placeFindings(70_000, [unusual('mail_rej_late', 798)], catchAll);
  assert.match(catchAllDoubted!.subtitle, /We leave out the most common single reason here, because a number behind it is unusual, not proven wrong\.$/);
  assert.doesNotMatch(catchAllDoubted!.subtitle, /The most common single reason:|required document|ID/);
  assert.doesNotMatch(catchAllDoubted!.action.body, /early|too late|fill in every ID/);
  assert.match(catchAllDoubted!.action.body, /sign the envelope the way you signed your registration/);
});

test('rejected ballots of voters whose other ballot was accepted make no finding alone, and bad/unusual counts never drop one', () => {
  const repeated = (share: number) => (rejected: number) => ({
    mail_rej_othcounted: Math.round(rejected * share),
    mail_rej_late: Math.round(rejected * (1 - share)),
  });
  // High only because of repeats -> dropped.
  assert.deepEqual(placeFindings(70_000, [], repeated(0.5)), []);
  // Still clearly higher + steady without repeats -> kept.
  assert.deepEqual(placeFindings(70_000, [], repeated(0.01)).map((f) => f.id), ['mail-17081-2024']);
  // Bayesian steady check on (N - R, D - R): 8% repeats drops adjusted lowEnd below peer p90 (3.46%).
  assert.deepEqual(placeFindings(70_000, [], repeated(0.08)), []);
  // Finding 1 planted negative control: unusual mail_rej_othcounted refuses adjustment and keeps the finding.
  const unusualRepeats = [{
    Year: 2024, level: 'office', eavs_row_id: '2024|IL|40', State_Abbr: 'IL',
    question: 'mail_rej_othcounted', number: 1330, lowest_other: 0, highest_other: 2, other_surveys: 6, reason: 'far_from_other_surveys', evidence: '',
  }];
  assert.deepEqual(placeFindings(70_000, unusualRepeats, repeated(0.5)).map((f) => f.id), ['mail-17081-2024']);
  // Finding 1 planted negative control: contradictory C9n > C9a cannot produce a negative rate or drop the finding.
  assert.deepEqual(
    placeFindings(70_000, [], (rejected) => ({ mail_rej_othcounted: rejected + 50 })).map((f) => f.id),
    ['mail-17081-2024'],
  );
});

test('how often ballot problems got fixed is background, and says so when too few similar counties reported it', () => {
  const [noCountyRate] = placeFindings(70_000);
  assert.deepEqual(noCountyRate!.checks.map((c) => c.id), ['same-state', 'own-past', 'state-records']);
  assert.ok(!noCountyRate!.context.some((c) => c.id === 'ballots-fixed'));

  // County reports 40% cure success, while only 4 similar counties (< 5 peer minimum) report a cure rate.
  const [fewPeers] = placeFindings(70_000, [], undefined, (i, year) =>
    year !== 2024 ? {} : i === 40 ? { eavs_mail_cure_success_rate: 0.4 } : i < 4 ? { eavs_mail_cure_success_rate: 0.8 } : {},
  );
  assert.ok(!fewPeers!.checks.some((c) => c.id === 'ballots-fixed'));
  const note = fewPeers!.context.find((c) => c.id === 'ballots-fixed')!;
  assert.equal(
    note.plainSummary,
    'In the federal survey, 40 in 100 voters with a ballot problem got it fixed, but too few similar counties reported that to compare.',
  );
  assert.match(note.technicalDetail, /eavs_mail_cure_success_rate=40\.0%.*\(n=4\)/);
});

test('slow mail is background too, next to how many rejected ballots came too late', () => {
  const late = (rejected: number) => ({ mail_rej_late: Math.round(rejected * 0.1), mail_rej_novotersign: Math.round(rejected * 0.9) });
  const mailAt = (
    here: number,
    reasons: (rejected: number) => Record<string, unknown> = late,
    unusual: Array<Record<string, unknown>> = [],
    tableExtra?: (index: number, year: number) => Record<string, unknown>,
  ) => placeFindings(70_000, unusual, reasons, (i, year) => ({ usps_spm_on_time_pct: i === 40 ? here : 90, ...tableExtra?.(i, year) }))[0]!;
  const note = (here: number, reasons?: (rejected: number) => Record<string, unknown>, unusual?: Array<Record<string, unknown>>) =>
    mailAt(here, reasons, unusual).context.find((c) => c.id === 'mail-delivery')!.plainSummary;
  assert.ok(!mailAt(80).checks.some((c) => /postal|mail-delivery/.test(c.id)));
  assert.match(
    note(80),
    /^The Postal Service scored whole districts in 2024, not single counties\. Around here, 80 in 100 pieces of mail were on time, a lower share than in three out of four counties\. The county said that [\d,]+ of its [\d,]+ rejected ballots came too late\.$/,
  );
  assert.match(note(95), /^The Postal Service scored .* Around here, 95 in 100 pieces of mail were on time\. The county said/);

  // Explicit mail_rej_late === 0 must be preserved as "none", 1 as "1", and missing or unusual omitted.
  assert.match(
    note(80, (rejected) => ({ mail_rej_late: 0, mail_rej_novotersign: rejected })),
    /The county said that none of its 2,660 rejected ballots came too late\.$/,
  );
  assert.match(
    note(80, (rejected) => ({ mail_rej_late: 1, mail_rej_novotersign: rejected - 1 })),
    /The county said that 1 of its 2,660 rejected ballots came too late\.$/,
  );
  assert.doesNotMatch(
    note(80, (rejected) => ({ mail_rej_novotersign: rejected })),
    /came too late/,
  );
  const unusualLate = [{
    Year: 2024, level: 'office', eavs_row_id: '2024|IL|40', State_Abbr: 'IL',
    question: 'mail_rej_late', number: 266, lowest_other: 0, highest_other: 2, other_surveys: 6, reason: 'far_from_other_surveys', evidence: '',
  }];
  assert.doesNotMatch(note(80, late, unusualLate), /came too late/);

  // Fewer than MIN_PEERS (5) counties with USPS scores must withhold the quartile claim.
  const [fewPostal] = placeFindings(70_000, [], late, (i) => ({ usps_spm_on_time_pct: i === 40 ? 80 : i < 3 ? 95 : null }));
  const fewPostalNote = fewPostal!.context.find((c) => c.id === 'mail-delivery')!;
  assert.doesNotMatch(fewPostalNote.plainSummary, /lower share than in three out of four counties/);
  assert.match(fewPostalNote.technicalDetail, /county 25th percentile withheld \(n=4\)/);

  // USPS scoring granularity switches from whole districts (<= 2024) to postal areas (> 2024).
  const sampleCounty = {
    year: 2024,
    mailRet: 70_000,
    mailRej: 2_660,
    mailRejReasons: [{ key: 'late', count: 0, clause: 'arrived too late', item: 'C9b', specific: true }],
    rates: { mail_rejection_rate: { value: 0.038, numerator: 2_660, denominator: 70_000, coverage: 1, missing: null } },
  } as unknown as Parameters<typeof mailDeliveryNote>[0];
  assert.match(mailDeliveryNote(sampleCounty, 0.8, { p25: 0.9, count: 40 }).plainSummary, /^The Postal Service scored whole districts in 2024, not single counties\./);
  assert.match(
    mailDeliveryNote({ ...sampleCounty, year: 2026 }, 0.8, { p25: 0.9, count: 40 }).plainSummary,
    /^The Postal Service scored postal areas in 2026, not single counties\./,
  );
});

test('polling and removals findings keep unusual sub-claims and checks off the page', () => {
  // Synthetic IL county FIPS (17501..17581) avoid colliding with real counties in answers/assets/corrections.csv.
  const synthFips = (i: number) => `17${String(501 + 2 * i)}`;
  const mkUnusual = (question: string, number: number) => ({
    Year: 2024, level: 'office', eavs_row_id: '2024|IL|40', State_Abbr: 'IL', question, number, lowest_other: 0, highest_other: 2, other_surveys: 6, reason: 'far_from_other_surveys', evidence: '',
  });
  const ids = Array.from({ length: 41 }, (_, i) => i);
  const runPolling = (unusual: Array<Record<string, unknown>> = [], years: number[] = [2020, 2024]) => {
    const survey = years.flatMap((year) =>
      ids.map((i) => {
        const stands = i === 40;
        const places = stands ? (year === 2024 ? 20 : 50) : 20;
        const ed = stands ? (year === 2024 ? 40_000 : 30_000) : 10_000 + 200 * (i % 5);
        const workers = stands ? (year === 2024 ? 80 : 200) : 100;
        const turnout = stands ? (year === 2024 ? 72_000 : 60_000) : 20_000;
        return {
          Year: year, State_Abbr: 'IL', eavs_row_id: `${year}|IL|${i}`, FIPSCode: `${synthFips(i)}00000`, county_fips: synthFips(i),
          regist_tot: stands ? 74_000 : 30_000, turnout_tot: turnout, turnout_ed: ed, pollplace_ed_tot: places, pworker_tot: workers,
        };
      }),
    );
    const store = buildCoreStoreFromTables({
      dimStates: [{ State_Abbr: 'IL', state_fips: '17', state_full: 'Illinois', is_territory: false }],
      dimCounties: ids.map((i) => ({ county_fips_2022: synthFips(i), State_Abbr: 'IL', county_name: `COUNTY ${i}` })),
      timeseries: survey,
      mart3: survey.map((s) => ({ Year: s.Year, State_Abbr: 'IL', county_fips_2022: s.county_fips, eavs_regist_tot: s.regist_tot })),
      mart4: survey.map((s) => ({
        Year: s.Year, State_Abbr: 'IL', county_fips_2022: s.county_fips,
        eavs_turnout_tot: s.turnout_tot, eavs_turnout_ed: s.turnout_ed, eavs_pworker_tot: s.pworker_tot,
        eavs_voters_per_pollworker: s.turnout_tot / s.pworker_tot,
      })),
      pollShocks: ids.map((i) => ({ county_fips_2022: synthFips(i), eavs_pollplace_ed_2020: i === 40 ? 50 : 20, eavs_pollplace_ed_2024: 20 })),
      waits: [
        {
          Year: 2024, State_Abbr: 'IL', county_fips_2022: synthFips(40),
          spae_direct_wait_mean_minutes: 40, spae_direct_wait_valid_n: 60,
          spae_state_wait_mean_minutes: 10, spae_state_wait_valid_n: 500,
        },
      ],
      errataRows: [],
      ericTimeline: [],
    });
    // Today POLLING_PLACE_YEARS only covers [2020, 2024]; when testing a 3-year history, seed the synthetic 2016 rate
    // so own-past has 2 earlier presidential years and same-state + own-past keeps the county listed without poll-workers.
    if (years.includes(2016)) {
      const c2016 = store.countyYearMap.get(`2016:${synthFips(40)}`);
      if (c2016) {
        c2016.pollingPlaces = 50;
        c2016.rates.voters_per_polling_place = { value: 600, numerator: 30_000, denominator: 50, coverage: 1, missing: null };
      }
    }
    return buildFindings(store, indexUnusual(unusual)).find((f) => f.id === `polling-${synthFips(40)}-2024`);
  };

  const pollClean = runPolling()!;
  assert.equal(pollClean.checks.find((c) => c.id === 'poll-workers')!.verdict, 'agrees');
  assert.match(pollClean.plainSentence, /cast in person on Election Day/);

  // A 40-minute wait by 60 survey answers is background, and one earlier year says nothing about what is usual.
  assert.deepEqual(pollClean.checks.map((c) => [c.id, c.verdict]), [['same-state', 'agrees'], ['own-past', 'no_data'], ['poll-workers', 'agrees']]);
  assert.match(pollClean.context.find((c) => c.id === 'waits')!.plainSummary, /^60 in-person voters who answered here said they waited about 40 minutes on average\./);

  // Without its poll workers (and with only one earlier year), this county stands out in one comparison of three, so it isn't on the list.
  assert.equal(runPolling([mkUnusual('pworker_tot', 80)]), undefined);
  assert.equal(runPolling([mkUnusual('turnout_tot', 72_000)]), undefined);

  // With two earlier presidential years (2016 and 2020), same-state + own-past = 2 of 3 keeps the county listed,
  // directly verifying unusual poll-worker omission and unusual turnout stripping of Election Day share prose.
  const pollUnusualWorkers = runPolling([mkUnusual('pworker_tot', 80)], [2016, 2020, 2024])!;
  assert.ok(pollUnusualWorkers, '3-year history should keep county listed via same-state + own-past');
  const workersCheck = pollUnusualWorkers.checks.find((c) => c.id === 'poll-workers')!;
  assert.equal(workersCheck.verdict, 'no_data');
  assert.match(workersCheck.plainSummary, /unusual, not proven wrong/);
  assert.doesNotMatch(workersCheck.plainSummary, /fewer poll workers/);

  const pollUnusualTurnout = runPolling([mkUnusual('turnout_tot', 72_000)], [2016, 2020, 2024])!;
  assert.ok(pollUnusualTurnout, '3-year history should keep county listed via same-state + own-past');
  assert.doesNotMatch(pollUnusualTurnout.plainSentence, /cast in person on Election Day/);
  assert.doesNotMatch(pollUnusualTurnout.subtitle, /cast in person on Election Day/);

  const runRemovals = (unusual: Array<Record<string, unknown>> = []) => {
    const survey = [2020, 2024].flatMap((year) =>
      ids.map((i) => {
        const stands = i === 40;
        const regist = stands ? 74_000 : 30_000;
        const remov = stands ? (year === 2024 ? 14_800 : 3_700) : Math.round(regist * (0.05 + 0.0008 * i));
        const novote = stands ? (year === 2024 ? 7_400 : 1_480) : 600;
        return {
          Year: year, State_Abbr: 'IL', eavs_row_id: `${year}|IL|${i}`, FIPSCode: `${synthFips(i)}00000`, county_fips: synthFips(i),
          regist_tot: regist, turnout_tot: Math.round(regist * 0.7), remov_tot: remov, remov_novote: novote,
        };
      }),
    );
    const store = buildCoreStoreFromTables({
      dimStates: [{ State_Abbr: 'IL', state_fips: '17', state_full: 'Illinois', is_territory: false }],
      dimCounties: ids.map((i) => ({ county_fips_2022: synthFips(i), State_Abbr: 'IL', county_name: `COUNTY ${i}` })),
      timeseries: survey,
      mart3: survey.map((s) => ({
        Year: s.Year, State_Abbr: 'IL', county_fips_2022: s.county_fips,
        eavs_regist_tot: s.regist_tot, eavs_remov_tot: s.remov_tot, eavs_remov_novote_a12e: s.remov_novote,
        eavs_purge_rate_tot: s.remov_tot / s.regist_tot, eavs_a12e_nonvoting_removal_rate: s.remov_novote / s.regist_tot,
        purge_vs_expected_churn_ratio: s.county_fips === synthFips(40) ? 3.2 : 1.0, expected_natural_churn_rate: 0.03,
      })),
      errataRows: [],
      ericTimeline: [],
    });
    return buildFindings(store, indexUnusual(unusual)).find((f) => f.id === `removals-${synthFips(40)}-2024`)!;
  };

  const remClean = runRemovals();
  assert.match(remClean.subtitle, /removed after not answering a mailed address check/);
  assert.match(remClean.basis.find((b) => b.id === 'not-voting')!.plainSummary, /10 in every 100 registered voters were removed/);

  const remUnusual = runRemovals([mkUnusual('remov_novote', 7_400)]);
  assert.doesNotMatch(remUnusual.subtitle, /removed after not answering a mailed address check/);
  assert.match(remUnusual.basis.find((b) => b.id === 'not-voting')!.plainSummary, /unusual, not proven wrong/);
  assert.doesNotMatch(remUnusual.basis.find((b) => b.id === 'not-voting')!.plainSummary, /10 in every 100/);
});

test('mail-reasons verifies filed values, rejects inverted ranges, guards blank row IDs, and keeps years and FIPS clean', () => {
  const rowA = { Year: 2024, State_Abbr: 'AL', eavs_row_id: '2024|AL|1', county_fips: '1001.0', mail_rej_tot: 100, mail_rej_late: 80 };
  const blankIdRow = { Year: 2024, State_Abbr: 'AL', eavs_row_id: '', county_fips: '01003', mail_rej_tot: 50, mail_rej_late: 50 };
  const missingIdRow = { Year: 2024, State_Abbr: 'AL', county_fips: '01005', mail_rej_tot: 40, mail_rej_late: 40 };
  const naFipsRow = { Year: 2024, State_Abbr: 'AL', eavs_row_id: '2024|AL|na', county_fips: 'NA', mail_rej_tot: 30, mail_rej_late: 30 };
  const olderYearRow = { Year: 2022, State_Abbr: 'AL', eavs_row_id: '2022|AL|1', county_fips: '01001', mail_rej_tot: 500, mail_rej_late: 500 };

  const annotated = withUnusual(
    [rowA, blankIdRow, missingIdRow, naFipsRow, olderYearRow],
    [
      // Mismatched filed value (79 != 80) must NOT mark unusual.
      { level: 'office', eavs_row_id: '2024|AL|1', question: 'mail_rej_late', number: 79, lowest_other: 0, highest_other: 2, other_surveys: 4 },
      // Blank and missing eavs_row_id must NEVER collide with blank/missing survey row IDs.
      { level: 'office', eavs_row_id: '', question: 'mail_rej_late', number: 50, lowest_other: 0, highest_other: 2, other_surveys: 4 },
      { level: 'office', question: 'mail_rej_late', number: 40, lowest_other: 0, highest_other: 2, other_surveys: 4 },
    ],
  );
  const byCounty = mailReasonsByCounty(annotated, []);
  // 'NA' FIPS rejected; '1001.0' normalized to '01001'; multi-year rows NOT merged (latest year 2024 wins).
  assert.equal(byCounty.has('000NA'), false);
  assert.equal(byCounty.get('01001')!.year, 2024);
  assert.equal(byCounty.get('01001')!.total, 100);
  assert.equal(byCounty.get('01001')!.reasons[0]!.unusual, undefined);
  assert.equal(byCounty.get('01003')!.reasons[0]!.unusual, undefined);
  assert.equal(byCounty.get('01005')!.reasons[0]!.unusual, undefined);

  // Inverted range (lowest > highest) rejects the bogus range string while preserving the unusual flag on exact value match.
  const inverted = mailReasonsByCounty(
    withUnusual([rowA], [{ level: 'office', eavs_row_id: '2024|AL|1', question: 'mail_rej_late', number: 80, lowest_other: 9, highest_other: 2, other_surveys: 4 }]),
    [],
  );
  assert.equal(inverted.get('01001')!.reasons[0]!.unusual, '');

  // Missing Year yields year: null, never NaN.
  const noYear = mailReasonsByCounty([{ county_fips: '01001', mail_rej_tot: 10, mail_rej_late: 10 }], []);
  assert.equal(noYear.get('01001')!.year, null);
});
