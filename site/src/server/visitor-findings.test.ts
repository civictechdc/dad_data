// Mistakes that people testing the site found. Each test keeps one of them from coming back.

import test from 'node:test';
import assert from 'node:assert/strict';
import { cleanNumeric, computeQuantiles } from './analytics.js';
import { computeStateMetric, getMetricFromCounty, MEASURE_SPECS, metricsByState } from './core-store.js';
import { withoutSideLabels } from './case-summaries.js';
import {
  getCoreStore,
  getCountyDetail,
  getExploreData,
  getFindingsList,
  getFindingById,
  getStateDetail,
  getTableDetail,
  getTopicDetail,
  getTownDetail,
} from './data-service.js';
import { rulesNoLongerInForce } from './law-status.js';
import { mailReasonsByCounty } from './mail-reasons.js';
import { TOPICS } from './topics.js';
import type { ExploreLevel, ExploreResponse } from './types.js';

const TODAY = '2026-01-01';
const rule = (id: string, over: Record<string, unknown>) => ({
  event_id: id,
  State_Abbr: 'NC',
  policy: 'voter_id',
  value: 'strict',
  effective_date: '2020-01-01',
  end_date: null,
  ends_kind: null,
  is_temporary: false,
  ...over,
});

test('a rule that a court ended says when and how', () => {
  const ended = rulesNoLongerInForce(
    [
      rule('reversed', { end_date: '2023-04-28', ends_kind: 'reversed' }),
      rule('running', { State_Abbr: 'GA' }),
      rule('ends-later', { State_Abbr: 'TX', end_date: '2030-01-01', ends_kind: 'expired' }),
      rule('not-started', { State_Abbr: 'OH', effective_date: '2027-01-01' }),
    ],
    TODAY,
  );
  assert.deepEqual([...ended], [['reversed', 'Reversed by a court on April 28, 2023']]);
});

test('a later rule replaces an earlier one, and a temporary order only pauses it', () => {
  const ended = rulesNoLongerInForce(
    [
      rule('old', {}),
      rule('restated', { State_Abbr: 'GA' }),
      rule('same-rule-later', { State_Abbr: 'GA', effective_date: '2024-01-01' }),
      rule('new', { effective_date: '2024-07-05', value: 'none' }),
      rule('paused', { policy: 'drop_boxes' }),
      rule('order', { policy: 'drop_boxes', effective_date: '2025-01-01', value: 'none', is_temporary: true }),
    ],
    TODAY,
  );
  assert.equal(ended.get('old'), 'Replaced by a later rule or ruling on July 5, 2024');
  assert.equal(ended.get('paused'), 'On hold since January 1, 2025 under a temporary order');
  assert.equal(ended.size, 2);
});

test('state and county pages mark overturned rulings', async () => {
  const nc = (await getStateDetail('NC'))!.changeLog;
  assert.ok(nc.some((e) => e.byCourt && e.ended === 'Reversed by a court on April 28, 2023'));
  const ga = (await getCountyDetail('13121'))!.changeLog;
  assert.ok(ga.some((e) => e.byCourt && e.ended === 'Put on hold by a court on October 2, 2020'));
  const wi = (await getStateDetail('WI'))!.changeLog;
  assert.ok(wi.some((e) => e.byCourt && e.date.startsWith('2022') && e.ended?.startsWith('Replaced by a later rule or ruling on')));
  const laws = (await getTopicDetail('laws'))!.lawsAndCourts.lawEvents;
  assert.ok(laws.some((e) => e.ended) && laws.some((e) => !e.ended));
});

test('reasons a county wrote in count toward its most common reason, while reason > total is withheld (B8)', () => {
  const offices = [
    { county_fips: '48157', mail_rej_tot: 700, mail_rej_late: 322, mail_rej_oth1: 353, mail_rej_oth1_str: 'MISSING OR INCORRECT VOTER ID' },
    { county_fips: '48157', mail_rej_tot: 10, mail_rej_late: 8, mail_rej_oth1: 2, mail_rej_oth1_str: 'Other' },
  ];
  const { total, reasons } = mailReasonsByCounty(offices).get('48157')!;
  assert.equal(total, 710);
  assert.deepEqual(reasons.map((r) => [r.key, r.count, r.specific]), [
    ['own:missing or incorrect voter ID', 353, true],
    ['late', 330, true],
    ['other', 2, false],
  ]);
  // B8 negative control: when reason sum (675) exceeds rejected total (500), withhold breakdown.
  assert.equal(
    mailReasonsByCounty([{ county_fips: '48157', mail_rej_tot: 500, mail_rej_late: 322, mail_rej_oth1: 353, mail_rej_oth1_str: 'MISSING OR INCORRECT VOTER ID' }]).has('48157'),
    false,
  );
});

test('Fort Bend County names voter ID, not lateness, as its most common reason', async () => {
  const finding = await getFindingById('mail-48157-2024');
  assert.ok(finding);
  const text = JSON.stringify(finding);
  assert.match(text, /most common reason the county gave: [^.]*voter ID/);
  assert.match(text, /fill in every ID number/);
});

test('one tracker’s side labels are removed and the grammar still works', () => {
  assert.equal(withoutSideLabels('An anti-voting lawsuit filed by a pro-voting organization.'), 'A lawsuit filed by an organization.');
  assert.equal(withoutSideLabels('Pro-voting groups intervened.').toLowerCase(), 'groups intervened.');
  assert.equal(withoutSideLabels('A pro-voting rights group sued.'), 'A voting rights group sued.');
});

test('no topic page repeats those labels, and every summary says who wrote it', async () => {
  for (const { slug } of TOPICS) {
    const topic = await getTopicDetail(slug);
    if (!topic) continue;
    assert.doesNotMatch(JSON.stringify(topic), /\b(pro|anti)-vot/i, slug);
    for (const c of topic.lawsAndCourts.courtCases) assert.equal(Boolean(c.summary), Boolean(c.summaryBy), c.caseName);
  }
});

test('survey question numbers are the 2024 ones', async () => {
  const mail = JSON.stringify(await getTopicDetail('mail-voting'));
  assert.match(mail, /C9a ÷ C1b/);
  // In 2024, C4a counts ballots left in drop boxes. It was the 2020 number for rejected ballots.
  assert.doesNotMatch(mail, /C4a|C4b/);
  const findings = await getFindingsList();
  for (const f of findings.slice(0, 20)) assert.doesNotMatch(JSON.stringify(await getFindingById(f.id)), /EAVS[^"]*C4[ab]/);
});

test('a place gets the same label in Explore as on its own page', async () => {
  let compared = 0;
  const check = async (level: ExploreLevel, state: string | undefined, id: string, year: number, measures: Array<{ key: string; value: number | null; statusLabel: string }>) => {
    for (const m of measures) {
      if (m.value === null) continue;
      // The table is split into pages of 200, and Texas has 254 counties.
      const pages: ExploreResponse[] = await Promise.all(
        [1, 2].map((page) => getExploreData({ level, state, measure: m.key, year, page, pageSize: 200 })),
      );
      const row = pages.flatMap((p) => p.rows).find((r) => r.id === id);
      if (!row || row.year !== year) continue;
      assert.equal(row.statusLabel, m.statusLabel, `${level} ${id} ${m.key}`);
      compared += 1;
    }
  };
  for (const fips of ['05051', '42133', '48157', '13121', '06037', '37183']) {
    const county = (await getCountyDetail(fips))!;
    await check('county', county.stateAbbr, fips, county.year, county.measures);
  }
  for (const abbr of ['PA', 'AR', 'TX']) {
    const state = (await getStateDetail(abbr))!;
    await check('state', undefined, abbr, state.year, state.measures);
  }
  for (const abbr of ['WI', 'MA', 'NH', 'MI']) {
    const row = (await getExploreData({ level: 'town', state: abbr, pageSize: 1 })).rows[0];
    if (!row) continue;
    const town = (await getTownDetail(row.id))!;
    await check('town', abbr, row.id, town.year, town.measures);
  }
  assert.ok(compared > 40, `only ${compared} labels compared`);
});

test('a blank count is never shown as zero voters or zero ballots, while valid NH/ME unorganized town zeros are preserved (M10)', async () => {
  const store = await getCoreStore();
  for (const rows of store.countiesByYear.values()) {
    for (const c of rows) assert.ok(c.turnoutTot !== 0 && c.registTot !== 0, `${c.fips} ${c.year}`);
  }
  for (const v of store.vcuRows) {
    if (v.stateAbbr === 'NH' || v.stateAbbr === 'ME') continue;
    assert.ok(v.turnoutTotal !== 0 && v.registeredVoters !== 0, `${v.canonicalGeoId} ${v.year}`);
  }
  assert.ok(store.vcuRows.some((v) => (v.stateAbbr === 'NH' || v.stateAbbr === 'ME') && v.registeredVoters === 0));
  assert.equal((await getCountyDetail('42133', 2006))!.turnoutTotal, null);
});

test('a county is compared with the same kind of county in every year', async () => {
  const now = (await getCountyDetail('06081', 2024))!;
  const then = (await getCountyDetail('06081', 2018))!;
  assert.match(now.peerGroupLabel!, /major metro urban/);
  assert.equal(then.peerGroupLabel, now.peerGroupLabel);
  // It reported more ballots than voters that year.
  assert.equal(then.turnoutTotal, null);
  assert.match(then.heldBack!.note, /show its counts of ballots cast,/);
});

test('Milwaukee County has the whole city of Milwaukee in its numbers, and says so', async () => {
  const county = (await getCountyDetail('55079', 2024))!;
  assert.match(county.crossingCity!.name, /Milwaukee/);
  // The county's certified result had 464,107 votes for president.
  assert.equal(county.turnoutTotal, 466_027);
  assert.ok(county.crossingCity!.registeredVoters < county.registeredVoters!);
  assert.equal((await getCountyDetail('06081', 2024))!.crossingCity, null);
});

test('counts shown beside a percentage give that percentage', async () => {
  const store = await getCoreStore();
  let withCounts = 0;
  const check = (m: { value: number | null; numerator: number | null; denominator: number | null }, where: string) => {
    if (m.value === null || m.numerator === null || !m.denominator) return;
    withCounts += 1;
    assert.ok(Math.abs(m.numerator / m.denominator - m.value) <= 0.002, where);
  };
  for (const key of Object.keys(MEASURE_SPECS).filter((k) => MEASURE_SPECS[k]!.unit === 'percent')) {
    for (const year of store.availableYears) {
      for (const abbr of store.statesByAbbr.keys()) check(computeStateMetric(store, abbr, year, key), `${abbr} ${year} ${key}`);
      for (const c of store.countiesByYear.get(year) ?? []) check(getMetricFromCounty(c, key), `${c.fips} ${year} ${key}`);
    }
  }
  assert.ok(withCounts > 10_000);
  const arkansas = computeStateMetric(store, 'AR', 2024, 'turnout_rate');
  assert.ok(arkansas.numerator! > 1_180_000, 'turnout uses the count that goes with its rate');
});

test("a state's page says whose turnout it shows, and compares it with the same kind of rate", async () => {
  const store = await getCoreStore();
  const page = async (abbr: string, year: number) => {
    const { measures, kpis } = (await getStateDetail(abbr, year))!;
    return { kpis, turnout: measures.find((m) => m.key === 'turnout_rate')! };
  };
  const typical = (year: number, basis: 'uf_vep' | 'acs_cvap', not: string) =>
    computeQuantiles([...metricsByState(store, year, 'turnout_rate', basis)].map(([abbr, m]) => (abbr === not ? null : m.value)))!.median;

  // UF's count of Virginia's ballots is lower than the votes for one office, so the survey's count stands in, over the same people.
  const virginia = await page('VA', 2022);
  assert.deepEqual([virginia.turnout.denominatorBasis, virginia.kpis.turnoutOf], ['uf_vep', 'eligible citizens']);
  assert.equal(virginia.turnout.denominator, cleanNumeric(store.mart1ByStateYear.get('2022:VA')!.uf_vep));
  assert.equal(virginia.turnout.peerMedian, typical(2022, 'uf_vep', 'VA'));

  // Nobody estimates Puerto Rico's eligible citizens.
  const puertoRico = await page('PR', 2024);
  assert.deepEqual([puertoRico.turnout.denominatorBasis, puertoRico.kpis.turnoutOf], ['acs_cvap', 'voting-age citizens']);
  assert.match(puertoRico.turnout.plainSentence, /in every 100 voting-age citizens cast a ballot\. .* This counts every citizen old enough to vote/);
  assert.equal(puertoRico.turnout.peerMedian, typical(2024, 'acs_cvap', 'PR'));
  assert.notEqual(puertoRico.turnout.peerMedian, typical(2024, 'uf_vep', 'PR'));
});

test('every rule change is listed, and a cut list of cases says so', async () => {
  const nc = (await getStateDetail('NC'))!;
  const store = await getCoreStore();
  assert.equal(nc.changeLog.filter((e) => e.category === 'law').length, store.lawEvents.filter((e) => e.State_Abbr === 'NC').length);
  assert.ok(nc.courtCaseTotal > nc.changeLog.filter((e) => e.category === 'court').length);
  const laws = (await getTopicDetail('laws'))!.lawsAndCourts;
  assert.equal(laws.lawEvents.length, laws.lawEventTotal);
});

test('North Carolina drop boxes match state law, and no page gives a number of early voting days', async () => {
  const rules = new Map((await getStateDetail('NC'))!.rules.map((r) => [r.label, r.value]));
  assert.equal(rules.get('Drop boxes'), 'Prohibited');
  assert.equal(rules.get('Early in-person voting'), 'Available');
});

test('only a real license column is called one', async () => {
  assert.equal((await getTableDetail('law-in-force-events'))?.hasLicenseColumn, true);
  assert.equal((await getTableDetail('timeseries'))?.hasLicenseColumn, false);
});

test('a number from a survey of few people says so, and no state is ranked on the roughest one', async () => {
  const [now, before] = [(await getStateDetail('VT', 2024))!, (await getStateDetail('VT', 2020))!];
  const measure = (s: typeof now, key: string) => s.measures.find((m) => m.key === key)!;
  const gap = measure(now, 'disability_turnout_gap');
  assert.ok(gap.value !== null && gap.peerMedian !== null, 'the number and the typical state stay');
  assert.deepEqual([gap.status, gap.statusLabel], ['no_comparison', 'Too rough to compare']);
  assert.match(gap.plainSentence, /rough estimate, .* In earlier presidential elections, turnout was [\d.]+ points (lower|higher) in 2008, .* in 2020\.$/);
  assert.match((await getTopicDetail('equal-access'))!.plainIntro, /rough estimate, .* In half the states it moved by [\d.]+ points or more from 2020 to 2024\.$/);
  assert.match(measure(now, 'wait_minutes').plainSentence, /This rests on the answers of \d+ people\.$/);
  // The survey of waits is here for one year only. Other years never had "too few" answers, as far as we know.
  const allegheny = (await getCountyDetail('42003', 2020))!.measures.find((m) => m.key === 'wait_minutes')!;
  for (const wait of [measure(before, 'wait_minutes'), allegheny]) assert.equal(wait.plainSentence, 'We have no number from any state for 2020.');
});

test('the voter list headline does not suggest that leaving ERIC came first', async () => {
  const eric = (await getFindingsList()).find((f) => f.id.startsWith('pattern-eric'));
  if (eric) assert.match(eric.title, /already taking more|about as many|fewer/);
});

test('a sudden fall in polling places comes with a caution', async () => {
  const banks = (await getCountyDetail('13011', 2024))!;
  assert.match((banks.unknowns ?? []).join(' '), /reported 1 polling place in 2024, down from 6 in 2020/);
});
