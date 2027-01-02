/**
 * Unit tests for the 2026 mail-ballot squeeze panel (`mail-squeeze-panel.ts`).
 * Covers triple-squeeze detection, postmark-grace/cure exclusions, NULL/heldBack guards,
 * Washoe all-NULL `funnel_identity_ok = true` guard (`V4-11-M3`), offline catalog guard, and serialization hygiene.
 */
import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore, CountyYearRecord } from '../core-store.js';
import { clearDdkCacheForTest, configureDdkClientForTest } from '../ddk-client.js';
import type { OptionalPanelLoader, Row } from '../topic-panels.js';
import { extractUsableFunnelLateCounts, hasUsableFunnelCounts, mailSqueezePanel } from './mail-squeeze-panel.js';

function countyRec(
  fips: string,
  stateAbbr: string,
  opts: { ret?: number | null; rej?: number | null; late?: number | null; rate?: number | null; heldBack?: CountyYearRecord['heldBack'] } = {},
): CountyYearRecord {
  const ret = opts.ret ?? 1000;
  const rej = opts.rej ?? 20;
  const late = opts.late ?? 10;
  const rate = opts.rate !== undefined ? opts.rate : ret !== null && ret > 0 && rej !== null ? rej / ret : null;
  return {
    year: 2024, fips, stateAbbr, mailRet: ret, mailRej: rej, mailRejLate: late,
    mailRejNoSig: 0, mailRejMismatch: 0, mailRejReasons: null,
    heldBack: opts.heldBack ?? null,
    rates: { mail_rejection_rate: { value: rate } },
  } as unknown as CountyYearRecord;
}

function makeStore(counties: CountyYearRecord[], contradictedFips: string[] = []): CoreStore {
  const states = new Map([
    ['AL', { abbr: 'AL', name: 'Alabama', isTerritory: false }],
    ['CA', { abbr: 'CA', name: 'California', isTerritory: false }],
    ['DC', { abbr: 'DC', name: 'District of Columbia', isTerritory: false }],
    ['FL', { abbr: 'FL', name: 'Florida', isTerritory: false }],
    ['NV', { abbr: 'NV', name: 'Nevada', isTerritory: false }],
    ['PA', { abbr: 'PA', name: 'Pennsylvania', isTerritory: false }],
    ['UT', { abbr: 'UT', name: 'Utah', isTerritory: false }],
    ['WI', { abbr: 'WI', name: 'Wisconsin', isTerritory: false }],
    ['WY', { abbr: 'WY', name: 'Wyoming', isTerritory: false }],
  ]);
  const countiesByFips = new Map([
    ['01071', { fips: '01071', name: 'Jackson County', stateAbbr: 'AL' }],
    ['06001', { fips: '06001', name: 'Alameda County', stateAbbr: 'CA' }],
    ['11001', { fips: '11001', name: 'District of Columbia', stateAbbr: 'DC' }],
    ['12001', { fips: '12001', name: 'Alachua County', stateAbbr: 'FL' }],
    ['32031', { fips: '32031', name: 'Washoe County', stateAbbr: 'NV' }],
    ['42003', { fips: '42003', name: 'Allegheny County', stateAbbr: 'PA' }],
    ['42049', { fips: '42049', name: 'Erie County', stateAbbr: 'PA' }],
    ['55063', { fips: '55063', name: 'La Crosse County', stateAbbr: 'WI' }],
    ['56039', { fips: '56039', name: 'Teton County', stateAbbr: 'WY' }],
  ]);
  const officesByStateYear = new Map(
    contradictedFips.length
      ? [['2024:WI', contradictedFips.map((fips) => ({ year: 2024, countyFips: fips, rejected: new Set(['mail_rejection_rate']) }))]]
      : [],
  );
  return {
    latestYear: 2024,
    catalog: { tableMap: new Map() },
    statesByAbbr: states,
    countiesByFips,
    countyYearMap: new Map(counties.map((c) => [`2024:${c.fips}`, c])),
    officesByStateYear,
  } as unknown as CoreStore;
}

const rto = (fips: string, state: string, name: string, overrides: Record<string, unknown> = {}): Row => ({
  county_fips_2022: fips, State_Abbr: state, county_name: name,
  res_weighted_dist_to_hub_miles: 80, rto_gt50mi_res_share: 0.9, is_rto_gt50mi_majority_county: true,
  cross_state_processing_res_share: 0, primary_processing_facility_state: state,
  rto_postmark_lag_risk_tier: 'high', ...overrides,
});

const law = (state: string, deadline: string | null, cure: string | null, year = 2026): Row => ({
  State_Abbr: state, Year: year, tpm_mail_receipt_deadline: deadline, tpm_mail_cure: cure,
});

const spm = (fips: string, days: number | null, onTime: number | null, year = 2026, mailClass = 'election_mail', zcta3Share: number | null = 1): Row => ({
  Year: year, county_fips_2022: fips, mail_class: mailClass,
  weighted_avg_days_to_deliver: days, weighted_on_time_pct: onTime, native_zcta3_weight_share: zcta3Share,
});

const loaderFor = (tables: Partial<Record<string, Row[]>>): OptionalPanelLoader => async (alias) => tables[alias] ?? [];

test('identifies strict triple-squeeze counties, excludes postmark-grace/cure/<=50mi, and scopes near comparison to tripleStates', async () => {
  const store = makeStore([
    countyRec('42049', 'PA', { ret: 10000, rej: 120, late: 50 }),
    countyRec('42003', 'PA', { ret: 4000, rej: 90, late: 40 }),
    countyRec('56039', 'WY', { ret: 2000, rej: 20, late: 16 }),
    countyRec('01071', 'AL', { ret: null, rej: null, late: null, rate: null }),
    countyRec('06001', 'CA', { ret: 5000, rej: 100, late: 40 }),
    countyRec('12001', 'FL', { ret: 5000, rej: 100, late: 40 }),
    // WI has 0 far counties in tripleStates, so its closer county MUST be excluded from `near`.
    countyRec('55063', 'WI', { ret: 5000, rej: 250, late: 200 }),
  ]);
  const panels = await mailSqueezePanel(store, loaderFor({
    'usps-rto-county-exposure-2026': [
      rto('42049', 'PA', 'ERIE COUNTY', { rto_gt50mi_res_share: 1, res_weighted_dist_to_hub_miles: 111.3 }),
      rto('42003', 'PA', 'ALLEGHENY COUNTY', { rto_gt50mi_res_share: 0.2, res_weighted_dist_to_hub_miles: 20, is_rto_gt50mi_majority_county: false }),
      rto('56039', 'WY', 'TETON COUNTY', {
        rto_gt50mi_res_share: 1, res_weighted_dist_to_hub_miles: 192.3,
        cross_state_processing_res_share: 0.98, primary_processing_facility_state: 'UT',
        rto_postmark_lag_risk_tier: 'critical',
      }),
      rto('01071', 'AL', 'JACKSON COUNTY', { rto_gt50mi_res_share: 1, res_weighted_dist_to_hub_miles: 97 }),
      rto('06001', 'CA', 'ALAMEDA COUNTY'),
      rto('12001', 'FL', 'ALACHUA COUNTY'),
      rto('55063', 'WI', 'LA CROSSE COUNTY', { rto_gt50mi_res_share: 0.3, res_weighted_dist_to_hub_miles: 35, is_rto_gt50mi_majority_county: false }),
    ],
    'law-in-force-master-panel': [
      law('PA', 'election_day', 'notice_only'), law('WY', 'election_day', 'no_notice'),
      law('AL', 'election_day', 'no_notice'), law('CA', 'postmark_grace', 'no_notice'),
      law('FL', 'election_day', 'notice_and_cure'), law('WI', 'election_day', 'no_notice'),
    ],
    'usps-spm-county-rollup': [
      spm('42049', 2.57, 85.4), spm('56039', 2.66, 78.4), spm('01071', 3.28, 76.2),
      spm('42049', 9.9, 10.0, 2024, 'election_mail'),
      spm('42049', 9.9, 10.0, 2026, 'single_piece_first_class'),
    ],
  }));
  const [panel] = panels;
  assert.ok(panel);
  assert.equal(panel.id, 'mail-squeeze-2026');
  assert.match(panel.text, /3 of 7 counties, in 3 states, had all three on Election Day 2026/);
  assert.match(panel.text, /In 1 of these counties, letters from the same state should take three days or more/);
  // Allegheny County (PA) is in tripleStates; La Crosse County (WI) has 0 far counties and is excluded from `near`.
  assert.match(panel.text, /But in 2024, a smaller share of mail ballots came too late there \(0\.55%\) than in the same states’ counties closer to a plant \(1\.0%\)\./);
  assert.match(panel.note!, /66 of 12,000 returned ballots in 2 counties with usable numbers, and 40 of 4,000 in 1 county closer to a plant\./);
  assert.match(panel.note!, /Alabama has no usable number of late ballots for 2024\./);
  assert.match(panel.note!, /Of the 7 counties compared, 1 is in states that also count ballots mailed in time that come later, and 1 in states that let voters fix a mistake\./);
  assert.match(panel.note!, /around Election Day 2026, by the first three digits of the ZIP code, so neighboring counties can show the same\./);
  assert.match(panel.note!, /This isn’t legal advice\./);
  assert.doesNotMatch(`${panel.text} ${panel.note}`, /\bcaused\b|\brisk score\b/i);
  assert.doesNotMatch(JSON.stringify(panels), /\bNaN\b|\bundefined\b|\bnull\b|No years/);

  assert.equal(panel.table!.columns[1], 'People over 50 miles from their plant');
  const rows = panel.table!.rows;
  assert.deepEqual(rows.map((r) => r[0]!.text), ['Erie County, PA', 'Teton County, WY', 'Jackson County, AL']);
  assert.equal(rows[0]![0]!.to, '/places/pa/42049');
  assert.equal(rows[0]![2]!.text, '2.6 days · 85.4% on time');
  assert.equal(rows[0]![4]!.text, 'Voters are told, with no set way to fix it');
  assert.equal(rows[0]![5]!.text, '50 of 10,000 (0.50%)');
  assert.equal(rows[1]![1]!.text, '100% (192 miles on average) · mail should take 3 days or more · sorted in Utah');
  assert.equal(rows[1]![4]!.text, 'No statewide rule to tell voters');
  assert.equal(rows[2]![5]!.text, 'No usable number');
  assert.equal(rows[2]![5]!.missing, true);
});

test('never coerces NULL, heldBack, missing postal/law/SPM, or contradicted counts to zero', async () => {
  const store = makeStore([
    countyRec('55063', 'WI', { ret: 5000, rej: 30, late: 20 }),
    countyRec('42049', 'PA', {
      ret: 1000, rej: 20, late: 10,
      heldBack: { counts: ['mail_rejected'], official: { mail_rejected: 20 }, note: 'post-release erratum', erratumIds: ['E1'] },
    }),
  ], ['55063']);
  const panels = await mailSqueezePanel(store, loaderFor({
    'usps-rto-county-exposure-2026': [
      rto('55063', 'WI', 'LA CROSSE COUNTY'),
      rto('42049', 'PA', 'ERIE COUNTY'),
      rto('56039', 'WY', 'TETON COUNTY', { rto_gt50mi_res_share: null, res_weighted_dist_to_hub_miles: null, is_rto_gt50mi_majority_county: null }),
      rto('01071', 'AL', 'JACKSON COUNTY'),
      rto('32031', 'NV', 'WASHOE COUNTY'),
    ],
    'law-in-force-master-panel': [
      law('WI', 'election_day', 'no_notice'), law('PA', 'election_day', 'notice_only'),
      law('WY', 'election_day', 'no_notice'), law('AL', 'election_day', null),
    ],
    'usps-spm-county-rollup': [spm('55063', null, null)],
  }));
  const [panel] = panels;
  assert.ok(panel);
  assert.equal(panel.table!.rows.length, 2);
  assert.match(panel.note!, /3 counties aren’t compared, because the distance or a rule is missing/);
  assert.doesNotMatch(JSON.stringify(panels), /\bNaN\b|\bundefined\b|\bnull\b|No years/);
  const wiRow = panel.table!.rows.find((r) => r[0]!.text === 'La Crosse County, WI')!;
  const paRow = panel.table!.rows.find((r) => r[0]!.text === 'Erie County, PA')!;
  assert.equal(wiRow[2]!.text, 'Not recorded');
  assert.equal(wiRow[2]!.missing, true);
  assert.equal(wiRow[5]!.text, 'No usable number');
  assert.equal(paRow[5]!.text, 'No usable number');
  assert.equal(paRow[5]!.missing, true);
  assert.doesNotMatch(panel.note!, /delivery times are the Postal Service/);
});

test('adapts postal granularity note for district-only, mixed fallback, and single D.C. critical county', async () => {
  const store = makeStore([countyRec('11001', 'DC', { ret: null, rej: null, late: null, rate: null })]);
  const baseTables = {
    'usps-rto-county-exposure-2026': [rto('11001', 'DC', 'DISTRICT OF COLUMBIA', { rto_postmark_lag_risk_tier: 'critical' })],
    'law-in-force-master-panel': [law('DC', 'election_day', 'no_notice')],
  };
  const [dcDistrict] = await mailSqueezePanel(store, loaderFor({
    ...baseTables,
    'usps-spm-county-rollup': [spm('11001', 2.4, 88.0, 2024, 'election_mail', 0)],
  }));
  assert.ok(dcDistrict);
  assert.match(dcDistrict.text, /^1 of 1 county, in D\.C\., had all three/);
  assert.match(dcDistrict.text, /letters from the same state should take three days or more/);
  assert.match(dcDistrict.text, /There is no usable number of late ballots there for 2024\./);
  assert.match(dcDistrict.note!, /^D\.C\. has no usable number|^District of Columbia has no usable number/);
  assert.match(dcDistrict.note!, /around Election Day 2024, by postal district, so/);

  const [dcMixed] = await mailSqueezePanel(store, loaderFor({
    ...baseTables,
    'usps-spm-county-rollup': [spm('11001', 2.1, 90.0, 2026, 'election_mail', 0.5)],
  }));
  assert.ok(dcMixed);
  assert.match(dcMixed.note!, /around Election Day 2026, mostly by the first three digits of the ZIP code, so/);
  assert.doesNotMatch(JSON.stringify([dcDistrict, dcMixed]), /\bNaN\b|\bundefined\b|\bnull\b|No years/);
});

test('guards against Washoe 32031 all-NULL funnel rows with funnel_identity_ok = true (V4-11-M3)', async () => {
  const washoeNull: Row = {
    Year: 2026, election_id: '2026_general', State_Abbr: 'NV', county_fips_2022: '32031',
    mail_channel: 'domestic_mail', stage_4_returned: null, stage_7_counted: null,
    stage_8_rejected_total: null, rej_postal_late: null, funnel_identity_ok: true,
  };
  assert.equal(hasUsableFunnelCounts(washoeNull), false);
  assert.equal(hasUsableFunnelCounts({ ...washoeNull, stage_4_returned: 0, stage_7_counted: 0, stage_8_rejected_total: 0 }), false);
  assert.equal(hasUsableFunnelCounts({ ...washoeNull, stage_4_returned: 100, stage_7_counted: 95, stage_8_rejected_total: 5 }), true);

  const usable = extractUsableFunnelLateCounts([
    washoeNull,
    { ...washoeNull, county_fips_2022: '42049', State_Abbr: 'PA', stage_4_returned: 200, stage_7_counted: 190, stage_8_rejected_total: 10, rej_postal_late: 4 },
    { ...washoeNull, county_fips_2022: '55063', State_Abbr: 'WI', stage_4_returned: 100, stage_7_counted: 98, stage_8_rejected_total: 2, rej_postal_late: 1 },
    { ...washoeNull, county_fips_2022: '55063', State_Abbr: 'WI', mail_channel: 'uocava_mail' },
  ], 2026);
  assert.equal(usable.has('32031'), false);
  assert.equal(usable.has('55063'), false);
  assert.deepEqual(usable.get('42049'), { returned: 200, late: 4, year: 2026 });

  const store = makeStore([countyRec('32031', 'NV', { ret: null, rej: null, late: null, rate: null })]);
  const [panel] = await mailSqueezePanel(store, loaderFor({
    'usps-rto-county-exposure-2026': [rto('32031', 'NV', 'WASHOE COUNTY')],
    'law-in-force-master-panel': [law('NV', 'election_day', 'no_notice')],
    'mail-lifecycle-funnel-7state': [
      washoeNull,
      { ...washoeNull, Year: 2024, election_id: '2024_general', funnel_identity_ok: null },
    ],
  }));
  assert.ok(panel);
  assert.equal(panel.table!.rows[0]![5]!.text, 'No usable number');
  assert.equal(panel.table!.rows[0]![5]!.missing, true);
});

test('matches funnel fallback year to displayed histYear (2024), populates finite sort without missing: true, and orders rows by fallback late count (V5-11-M1)', async () => {
  const store = makeStore([
    countyRec('01071', 'AL', { ret: 1000, rej: 15, late: 5 }),
    countyRec('42049', 'PA', { ret: null, rej: null, late: null, rate: null }),
    countyRec('55063', 'WI', { ret: null, rej: null, late: null, rate: null }),
  ]);
  const [panel] = await mailSqueezePanel(store, loaderFor({
    'usps-rto-county-exposure-2026': [
      rto('01071', 'AL', 'JACKSON COUNTY'),
      rto('42049', 'PA', 'ERIE COUNTY'),
      rto('55063', 'WI', 'LA CROSSE COUNTY'),
    ],
    'law-in-force-master-panel': [
      law('AL', 'election_day', 'no_notice'),
      law('PA', 'election_day', 'notice_only'),
      law('WI', 'election_day', 'no_notice'),
    ],
    'mail-lifecycle-funnel-7state': [
      // Higher-FIPS PA county with 2024_general fallback (12 late) must sort ABOVE lower-FIPS AL county (5 hist late).
      {
        Year: 2024, election_id: '2024_general', State_Abbr: 'PA', county_fips_2022: '42049',
        mail_channel: 'domestic_mail', stage_4_returned: 2000, stage_7_counted: 1960,
        stage_8_rejected_total: 40, rej_postal_late: 12, funnel_identity_ok: true,
      },
      // 2026 general row MUST NOT leak into the 2024 column.
      {
        Year: 2026, election_id: '2026_general', State_Abbr: 'WI', county_fips_2022: '55063',
        mail_channel: 'domestic_mail', stage_4_returned: 3000, stage_7_counted: 2950,
        stage_8_rejected_total: 50, rej_postal_late: 25, funnel_identity_ok: true,
      },
    ],
  }));
  assert.ok(panel?.table);
  assert.equal(panel.table.columns[5], 'Rejected as late, 2024');
  // Row ordering: Erie County PA (12 fallback late) > Jackson County AL (5 hist late) > La Crosse County WI (no usable 2024 count).
  assert.deepEqual(panel.table.rows.map((r) => r[0]!.text), ['Erie County, PA', 'Jackson County, AL', 'La Crosse County, WI']);
  assert.equal(panel.table.rows[0]![5]!.text, '12 of 2,000 (0.60%, 2024 state file)');
  assert.equal(panel.table.rows[0]![5]!.sort, 12);
  assert.equal(panel.table.rows[0]![5]!.missing, undefined);
  assert.equal(panel.table.rows[2]![5]!.text, 'No usable number');
  assert.equal(panel.table.rows[2]![5]!.missing, true);
});

test('returns empty array gracefully when tables are empty, no county qualifies, or offline catalog omits aliases', async () => {
  const store = makeStore([]);
  assert.deepEqual(await mailSqueezePanel(store, loaderFor({})), []);
  assert.deepEqual(await mailSqueezePanel(store, loaderFor({
    'usps-rto-county-exposure-2026': [rto('06001', 'CA', 'ALAMEDA COUNTY')],
    'law-in-force-master-panel': [law('CA', 'postmark_grace', 'notice_and_cure')],
  })), []);

  let fetches = 0;
  clearDdkCacheForTest();
  configureDdkClientForTest({
    fetchFn: async () => {
      fetches += 1;
      throw new Error('Unexpected network fetch in offline unit test');
    },
  });
  try {
    assert.deepEqual(await mailSqueezePanel(store), []);
    assert.equal(fetches, 0);
  } finally {
    clearDdkCacheForTest();
  }
});
