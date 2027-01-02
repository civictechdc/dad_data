// One rule decides whether a number can be used. These checks run over every state, county, year and rate.
import assert from 'node:assert/strict';
import test from 'node:test';
import { formatAuditRule, MIN_PEERS } from './analytics.js';
import { auditabilityFor } from './auditability.js';
import { BEHIND_WORKER_RATE, buildDreAuditSummary, computeStateMetric, getMetricFromCounty, getMetricFromVcu, MEASURE_SPECS, nationalRate, usableIn } from './core-store.js';
import { exportExploreCsv, getAllStatesSummary, getCoreStore, getCountyDetail, getDistrictDetail, getFindingById, getFindingsList, getQuestionDetail, getStateDetail, getTopicDetail } from './data-service.js';
import { loadParquetTable } from './ddk-client.js';
import { isChecked, isRateKey, isStatewideForRate, partOf, RATES, whyUnusable, type Metric, type RateKey } from './offices.js';
import { rejectedForReasons } from './provisional-reasons.js';
import { coverageOf, MAX_MISSING_COUNTY_SHARE, MIN_COVERAGE, MIN_FULL_STATE_COVERAGE } from './state-rate-math.js';

const RATE_KEYS = Object.keys(RATES) as RateKey[];
const MEASURES = Object.keys(MEASURE_SPECS);
const store = await getCoreStore();
const states = [...store.statesByAbbr.values()].filter((s) => !s.isTerritory);

function* everyStateYear() {
  for (const year of store.availableYears) for (const s of states) yield { year, abbr: s.abbr, where: `${s.abbr} ${year}` };
}

function* everyMetric(): Generator<[string, Metric, string]> {
  for (const { year, abbr, where } of everyStateYear()) for (const key of [...MEASURES, ...RATE_KEYS]) yield [`${where} ${key}`, computeStateMetric(store, abbr, year, key), key];
  for (const rows of store.countiesByYear.values()) for (const c of rows) for (const key of MEASURES) yield [`${c.fips} ${c.year} ${key}`, getMetricFromCounty(c, key), key];
  for (const v of store.vcuRows) for (const key of MEASURES) yield [`${v.canonicalGeoId} ${v.year} ${key}`, getMetricFromVcu(v, key), key];
}

test('no share is above 100%, every rate is its own counts divided, and a missing one has a reason', () => {
  let rates = 0;
  for (const [where, m, key] of everyMetric()) {
    assert.equal(m.value === null, m.missing !== null, where);
    if (m.value === null || !(key in RATES)) continue;
    const { isShare, scale } = RATES[key as RateKey];
    rates += 1;
    if (isShare) assert.ok(m.value <= scale, `${where}: ${m.value}`);
    assert.ok(Math.abs((m.numerator! / m.denominator!) * scale - m.value) < 1e-9, where);
  }
  assert.ok(rates > 200_000, String(rates));
});

test("every state rate is the sum of its usable offices, with both counts from the same office", () => {
  let checked = 0;
  for (const { year, abbr, where } of everyStateYear()) {
    const offices = store.officesByStateYear.get(`${year}:${abbr}`) ?? [];
    for (const key of RATE_KEYS) {
      const m = computeStateMetric(store, abbr, year, key);
      if (m.value === null) continue;
      const used = offices.filter((o) => whyUnusable(o, key, o.heldInState, o.rejected, { notApplicable: o.notApplicable, notAvailable: o.notAvailable }) === null);
      const sum = (count: 'part' | 'whole') => used.reduce((total, o) => total + o[RATES[key][count]]!, 0);
      assert.deepEqual([m.numerator, m.denominator], [sum('part'), sum('whole')], `${where} ${key}`);
      assert.ok(m.coverage >= MIN_COVERAGE, `${where} ${key}`);
      checked += 1;
    }
  }
  assert.ok(checked > 2_500, String(checked));
});

test('a state has no rate where one county without a number is more than 15% of it', () => {
  let hidden = 0;
  for (const { year, abbr, where } of everyStateYear()) {
    for (const key of RATE_KEYS) {
      const offices = usableIn(store, abbr, year, key) ?? [];
      if (!isChecked(key, year) || offices.some((o) => isStatewideForRate(o, key))) continue;
      const { share, largestMissing } = coverageOf(offices.map((o) => partOf(o, key, 'state')));
      const m = computeStateMetric(store, abbr, year, key);
      if (m.value !== null) assert.ok(share >= MIN_COVERAGE && largestMissing.share <= MAX_MISSING_COUNTY_SHARE, `${where} ${key}`);
      else if (share >= MIN_COVERAGE && largestMissing.share > MAX_MISSING_COUNTY_SHARE) {
        assert.match(m.missing!, /^few_(counties|towns)$/, `${where} ${key}`);
        hidden += 1;
      }
    }
  }
  assert.ok(hidden >= 5, String(hidden));
});

test('a total that is known to be wrong says nothing about its parts', () => {
  // Louisiana's parishes gave 0 voters taken off the list in 2006, next to thousands taken off for not voting.
  const parish = { registered: 1000, removed: 0, removedNotVoting: 40 };
  assert.equal(whyUnusable(parish, 'nonvoting_removal_rate'), 'mismatch');
  assert.equal(whyUnusable(parish, 'nonvoting_removal_rate', new Set(['removed'] as const)), null);
  assert.equal(whyUnusable({ ...parish, removed: null }, 'nonvoting_removal_rate'), null);
});

test('a state counts exactly the counties whose own pages show the rate', () => {
  let checked = 0;
  for (const { year, abbr, where } of everyStateYear()) {
    const offices = store.officesByStateYear.get(`${year}:${abbr}`) ?? [];
    const counties = (store.countiesByYear.get(year) ?? []).filter((c) => c.stateAbbr === abbr);
    // Offices that cross county lines, or whose numbers only traded rows, are in the state's rate and in no county's.
    if (!counties.length || offices.some((o) => !o.countyFips)) continue;
    for (const key of RATE_KEYS) {
      const { uses } = RATES[key];
      if (offices.some((o) => uses.some((count) => o.held.has(count))) || counties.some((c) => c.heldBack?.counts.some((count) => uses.includes(count)))) continue;
      const m = computeStateMetric(store, abbr, year, key);
      const own = counties.map((c) => getMetricFromCounty(c, key));
      if (m.value === null || own.some((c) => c.value === null && c.coverage > 0)) continue;
      assert.equal(m.numerator, own.reduce((sum, c) => sum + (c.numerator ?? 0), 0), `${where} ${key}`);
      assert.equal(m.denominator, own.reduce((sum, c) => sum + (c.denominator ?? 0), 0), `${where} ${key}`);
      checked += 1;
    }
  }
  // Mail counts that mix in early voters are left out, so some states have no mail rate to compare.
  assert.ok(checked > 2_000, String(checked));
});

/** The column that has each county rate, by downloadable table. */
const COUNTY_COLUMNS = {
  'mart-2-mail-rejection-lost-votes': { mail_return_rate: 'eavs_mail_return_rate', mail_rejection_rate: 'eavs_mail_rejection_rate' },
  'mart-3-list-maintenance-policy': { purge_rate: 'eavs_purge_rate_tot', nonvoting_removal_rate: 'eavs_a12e_nonvoting_removal_rate' },
  'mart-4-polling-access-voter-exp': { voters_per_pollworker: 'eavs_voters_per_pollworker' },
};

test("a county's page and the downloadable tables give the same number", async () => {
  // The tables keep a number that rests on a marked one, and flag the county. The page leaves it out. A marked mail
  // count also decides whether the office's other mail counts contradict each other.
  // Decision A3 (Wave 1B / Wave 2) tightened impossibleMail to reject all counted + rejected > returned (zero <1% tolerance);
  // pre-Wave-1B published mart-2 tables still included offices in the (returned, 1.01 * returned) overage band.
  const marked = new Set<string>();
  const strictA3MailOverage = new Set<string>();
  for (const offices of store.officesByStateYear.values()) {
    for (const o of offices) {
      for (const count of o.heldInCounty) marked.add(`${o.year}:${o.countyFips}:${count}`);
      if ([...o.held].some((count) => count.startsWith('mail'))) marked.add(`${o.year}:${o.countyFips}:mail_returned`);
      const ret = o.held.has('mail_returned') ? null : (o.mailReturned ?? null);
      const cnt = o.held.has('mail_counted') ? null : (o.mailCounted ?? null);
      const rej = o.held.has('mail_rejected') ? null : (o.mailRejected ?? null);
      if (ret !== null && cnt !== null && rej !== null && Math.max(cnt, rej) <= ret && cnt + rej > ret && cnt + rej < 1.01 * ret) {
        strictA3MailOverage.add(`${o.year}:${o.countyFips}`);
      }
    }
  }
  const differ: string[] = [];
  let checked = 0;
  for (const [table, columns] of Object.entries(COUNTY_COLUMNS)) {
    for (const row of await loadParquetTable(table, ['Year', 'county_fips_2022', ...Object.values(columns)])) {
      const place = `${row.Year}:${row.county_fips_2022}`;
      const county = store.countyYearMap.get(place);
      if (!county) continue;
      for (const [key, column] of Object.entries(columns)) {
        const uses = isRateKey(key) ? RATES[key].uses : BEHIND_WORKER_RATE;
        if (uses.some((count) => marked.has(`${place}:${count}`) || county.heldBack?.counts.includes(count))) continue;
        if ((key === 'mail_return_rate' || key === 'mail_rejection_rate') && strictA3MailOverage.has(place)) continue;
        const [page, inTable] = [getMetricFromCounty(county, key).value, row[column] == null ? null : Number(row[column])];
        // The tables drop a number sooner where a tenth of the voters live in towns without an answer, as many did before 2014.
        if (Number(row.Year) < 2014 && (page === null || inTable === null)) continue;
        checked += 1;
        if (page === null || inTable === null ? page !== inTable : Math.abs(page - inTable) > 1e-6 * page) differ.push(`${place} ${key}: ${page} on the page, ${inTable} in the table`);
      }
    }
  }
  assert.deepEqual(differ, []);
  assert.ok(checked > 100_000, String(checked));
  // In 2024, Essex and Essex Junction stand on each other's row. Both are in Chittenden County, so its total holds.
  const { numerator, denominator, coverage } = getMetricFromCounty(store.countyYearMap.get('2024:50007')!, 'purge_rate');
  assert.deepEqual([numerator, denominator, coverage], [12_606, 129_672, 1]);
});

test("a town's page has every number that the survey has and nothing marks", () => {
  // The town table is made at a data release, so it still leaves out a number whose mark was taken back since then.
  const byCode = new Map([...store.officesByStateYear.values()].flat().map((o) => [`${o.year}:${o.stateAbbr}:${o.code}`, o]));
  let checked = 0;
  for (const v of store.vcuRows) {
    const o = byCode.get(`${v.year}:${v.stateAbbr}:${v.canonicalGeoId.replace(/^[A-Z]{2}_/, '')}`);
    if (!o) continue;
    checked += 1;
    for (const [shown, sent, kind] of [[v.registeredVoters, o.registered, 'registered'], [v.turnoutTotal, o.ballots, 'ballots'], [v.removTot, o.removed, 'removed']] as const) {
      if (sent !== null && !o.held.has(kind)) assert.notEqual(shown, null, `${v.year} ${v.stateAbbr} ${v.jurisdictionName}: ${kind} ${sent}`);
    }
  }
  assert.ok(checked > 25_000, String(checked));
});

test('a number that an office sent in is never called "not reported"', () => {
  for (const { year, abbr, where } of everyStateYear()) {
    const offices = store.officesByStateYear.get(`${year}:${abbr}`) ?? [];
    for (const key of RATE_KEYS) {
      if (computeStateMetric(store, abbr, year, key).missing !== 'not_reported') continue;
      const sent = offices.filter((o) => o[RATES[key].part] != null && o[RATES[key].whole] !== 0);
      assert.equal(sent.length, 0, `${where} ${key}`);
    }
  }
});

test('where only the number that a rate divides by is missing, the page shows the other one', async () => {
  const alabama = (await getStateDetail('AL', 2024))!.measures.find((m) => m.key === 'mail_rejection_rate')!;
  assert.equal(alabama.formattedValue, 'Not reported in full');
  assert.match(alabama.plainSentence, /^We have a count of rejected mail ballots in Alabama in 2024 \([\d,]+\), but no usable count of mail ballots sent back\./);
});

test('states that file one report have state rates', async () => {
  for (const year of store.availableYears.filter((y) => y >= 2008)) {
    assert.ok(RATE_KEYS.some((key) => computeStateMetric(store, 'AK', year, key).value !== null), `AK ${year}`);
  }
  assert.ok(computeStateMetric(store, 'NY', 2008, 'mail_rejection_rate').value !== null);
  const alaska = (await getStateDetail('AK', 2024))!;
  assert.match(alaska.measures.find((m) => m.key === 'voters_per_pollworker')!.plainSentence, /needs county reports/);
});

test('a state is not said to have sent no poll workers when its offices did', async () => {
  for (const { year, abbr, where } of everyStateYear()) {
    const key = 'voters_per_pollworker';
    if (computeStateMetric(store, abbr, year, key).missing !== 'not_reported') continue;
    const [counties, towns] = [(store.countiesByYear.get(year) ?? []).filter((c) => c.stateAbbr === abbr), store.vcuByStateYear.get(`${year}:${abbr}`) ?? []];
    // Places where almost everyone votes by mail take nothing away from the state's number. Nor is a code a number: -99 or -88.
    const sentNone = /^(not_reported|not_available|not_applicable|none_to_count)$/;
    for (const c of counties) assert.match(getMetricFromCounty(c, key).missing!, sentNone, `${where} ${c.fips}`);
    for (const v of towns) assert.match(getMetricFromVcu(v, key).missing!, sentNone, `${where} ${v.canonicalGeoId}`);
  }
  const mississippi = (await getStateDetail('MS', 2022))!.measures.find((m) => m.key === 'voters_per_pollworker')!;
  assert.equal(mississippi.formattedValue, 'Seems calculated');
  assert.match(mississippi.plainSentence, /seem to be worked out/);
});

test('D.C. has one county, and both pages show the same rates', () => {
  for (const year of store.availableYears) {
    const dc = store.countyYearMap.get(`${year}:11001`);
    if (!dc) continue;
    for (const key of RATE_KEYS) assert.equal(getMetricFromCounty(dc, key).value, computeStateMetric(store, 'DC', year, key).value, `${year} ${key}`);
  }
  assert.equal(store.countyYearMap.get('2008:11001')!.turnoutTot, null);
});

test('polling places are shown for the two checked elections only, and the page says why', async () => {
  for (const { year, abbr, where } of everyStateYear()) {
    if (year !== 2020 && year !== 2024) assert.equal(computeStateMetric(store, abbr, year, 'voters_per_polling_place').missing, 'other_years', where);
  }
  const line = (await getStateDetail('OH', 2022))!.measures.find((m) => m.key === 'voters_per_polling_place')!;
  assert.equal(line.formattedValue, 'Not checked');
  assert.match(line.plainSentence, /only for 2020 and 2024/);
});

test("a state's rules are the ones in force that year, or none", async () => {
  for (const { year, abbr, where } of everyStateYear()) {
    if (abbr !== 'OH' && abbr !== 'NC') continue;
    const { rules } = (await getStateDetail(abbr, year))!;
    assert.equal(rules.length > 0, year >= 2016, where);
    const audit = rules.find((r) => r.source === 'Verified Voting');
    if (year < 2024 && audit) assert.equal(audit.value, 'Not recorded', where);
  }
  assert.equal(formatAuditRule(null, null), 'Not recorded');
  assert.equal(formatAuditRule(false, null), 'Not recorded');
  assert.equal(formatAuditRule(false, false), 'State law did not require an audit');
});

test('sentences about a place are whole, and say how much they rest on', async () => {
  let partial = 0;
  // Every election, because only a rate that covers 80% to 85% of a state's voters says how many it covers.
  for (const { year, abbr } of everyStateYear()) {
    const state = (await getStateDetail(abbr, year))!;
    for (const m of state.measures) {
      const where = `${abbr} ${year} ${m.key}: ${m.plainSentence}`;
      assert.doesNotMatch(m.plainSentence, /^None\b|\b1 voters\b|—|undefined|null/, where);
      assert.notEqual(m.plainSentence, '', where);
      if (m.peerMedian !== null) assert.ok(m.value === null || Number(/from (\d+) with a number/.exec(m.plainSentence)?.[1]) >= MIN_PEERS, where);
      const { coverage } = computeStateMetric(store, abbr, year, m.key);
      const covers = m.value !== null && coverage < MIN_FULL_STATE_COVERAGE;
      assert.equal(/This covers about \d+% of the voters in/.test(m.plainSentence), covers, where);
      if (covers) partial += 1;
    }
  }
  assert.ok(partial > 50, String(partial));
});

test('a county of unknown size is not compared with any group', async () => {
  const kalawao = (await getCountyDetail('15005', 2024))!;
  assert.equal(kalawao.peerCount, 0);
  assert.equal(kalawao.peerGroupLabel, null);
  assert.ok(kalawao.measures.every((m) => m.peerMedian === null));
});

test('drop boxes are set against active voters, as their description says', () => {
  let checked = 0;
  for (const c of store.countiesByYear.get(2024)!) {
    const m = getMetricFromCounty(c, 'dropboxes_per_100k');
    if (m.value === null || c.registActv === null || c.heldBack) continue;
    if (m.coverage === 1) assert.equal(m.denominator, c.registActv, c.fips);
    checked += 1;
  }
  assert.ok(checked > 1_000);
});

test('findings about provisional ballots and vote centers claim only what the numbers show', async () => {
  for (const card of await getFindingsList()) {
    const text = JSON.stringify(await getFindingById(card.id));
    if (card.id.startsWith('provisional')) assert.doesNotMatch(card.title, /as often/, card.title);
    assert.doesNotMatch(text, /could go to any polling place|appears to use vote centers/);
  }
});

test('a county that filed its precincts as polling places is not on the list of drops, but on its own', async () => {
  const [drops, unsure] = (await getTopicDetail('polling-places'))!.panels;
  const counties = (p: typeof drops) => p!.table!.rows.map((r) => r[0]!.text);
  assert.ok(counties(drops).includes('Cook County, IL') && !counties(drops).includes('Allegheny County, PA'));
  assert.ok(counties(unsure).includes('Allegheny County, PA'));
  assert.match(unsure!.note!, /For Pennsylvania, the survey has 9,155 polling places in 2020 and the list has 7,919\./);
  const placesOf = async (abbr: string, year: number) => (await getStateDetail(abbr, year))!.measures.find((m) => m.key === 'voters_per_polling_place')!.plainSentence;
  assert.match(await placesOf('PA', 2020), /the same number for polling places as for precincts/);
  assert.doesNotMatch(await placesOf('PA', 2024), /precincts/);
});

test('the provisional ballot counts say what they count, and agree with each other', async () => {
  const share = nationalRate(store, 2024, 'provisional_share_rejected');
  assert.ok(share.denominator! > 1_600_000 && share.numerator! < 500_000);
  assert.ok(share.numerator! / share.denominator! < 0.3, 'an office that gave only rejected ballots would add a false 100%');
  const votes = (await getTopicDetail('votes'))!.kpis.find((k) => k.label === 'Provisional ballots rejected')!;
  assert.match(votes.detail, /^Of 1\.7M provisional ballots that offices decided on/);
  const question = (await getQuestionDetail('provisional'))!.kpis.find((k) => k.label === votes.label)!;
  assert.deepEqual([question.value, question.detail], [votes.value, votes.detail]);
});

test('the reasons for rejected provisional ballots are shown for the country and on a county\'s finding', async () => {
  const panel = (await getTopicDetail('votes'))!.panels.find((p) => p.id === 'provisional-reasons')!;
  // The survey's own report for 2024 says 52.2%, of the states that gave a number for this reason.
  assert.deepEqual([panel.bars![0]!.label, Math.round(panel.bars![0]!.value * 20) / 20], ['Not registered in the state', 0.5]);
  assert.ok(panel.bars!.reduce((sum, b) => sum + b.value, 0) > 0.97, 'the bars add up to all ballots but the rarest reasons');
  assert.match(panel.note!, /^Covers 9\d% of the rejected ballots, .* It leaves out most or all of .*Mississippi/);
  const { places, rejected } = rejectedForReasons(store, 2024);
  assert.ok(places.every((p) => p.reasons.reduce((sum, r) => sum + r.count, 0) === p.rejected));
  assert.ok(Math.abs(rejected / nationalRate(store, 2024, 'provisional_share_rejected').numerator! - 1) < 0.01);

  const finding = (await getFindingById('provisional-04001-2024'))!;
  assert.match(finding.subtitle, /The most common reason the county gave: about 34 in every 100 rejected ballots were cast in the wrong precinct\.$/);
  assert.match(finding.context.find((n) => n.id === 'reasons')!.technicalDetail!, /^E3d wrong-precinct 443, .* of 1,287 rejected \(E1d\)/);
  assert.ok(finding.unknowns.includes('Why each ballot was rejected, beyond the reasons the county reported.'));
});

test('Election Day registration counts D.C. by name and leaves out early voting only', async () => {
  const laws = (await getTopicDetail('laws'))!;
  const rule = laws.panels.find((p) => p.id === 'in-force')!;
  assert.equal(rule.bars!.find((b) => /Election Day/.test(b.label))!.formatted, '21 states and D.C.');
  assert.match(rule.note!, /North Carolina/);
  assert.match(rule.note!, /North Dakota either way/);
  // The tables of laws already have the rules of 2026, before the federal survey has its numbers.
  assert.match(rule.eyebrow, /Election Day 2026/);
  assert.match(laws.plainIntro, /^Between the 2024 and 2026 elections, \d+ voting rules changed in \d+ states/);
  const changed = laws.panels.find((p) => p.id === 'rule-changes')!.table!.rows.map((r) => r.map((c) => c.text));
  assert.ok(changed.some((r) => r[0] === 'Ohio' && r[1] === 'Mail ballot deadline' && r[3] === 'Must arrive by Election Day' && r[4] === 'March 20, 2026'));
  assert.ok(!changed.some((r) => r[0] === 'Hawaii'), 'five business days are 8 days in 2024 and 7 in 2026');
});

test("a county lists its own reporting errors, not another county's, and names a town missing from its totals", async () => {
  const pierce = (await getCountyDetail('55093', 2024))!;
  assert.doesNotMatch(JSON.stringify(pierce.errata), /Trempealeau/);
  assert.equal(pierce.turnoutTotal, null);
  assert.match(pierce.heldBack!.note, /at least one town in Pierce County/);
  assert.doesNotMatch(JSON.stringify(pierce.inconsistent), /Trempealeau/);
  assert.match(JSON.stringify((await getCountyDetail('55121', 2024))!.inconsistent!.reasons), /Trempealeau/);
  assert.match((await getCountyDetail('23003', 2016))!.unknowns!.join(' '), /total of ballots cast leaves out Connor Twp, which sent no usable number/);
});

test('each town goes with its own row of the survey, whatever code the row has', () => {
  const plain = (name: string) => name.replace(/ - .* County$/, '').toUpperCase();
  const off = [...store.officeOfTown]
    .filter(([t, o]) => plain(o.name) !== plain(t.surveyName ?? t.jurisdictionName))
    .map(([t, o]) => `${t.year} ${t.stateAbbr} ${t.canonicalGeoId} ${t.jurisdictionName}: ${o.name}`);
  assert.deepEqual(off, []);
});

test('the map, the ranking, the download and the state page give one number', async () => {
  for (const measure of ['mail_rejection_rate', 'purge_rate', 'uocava_rejection_rate']) {
    const { csv } = await exportExploreCsv({ measure, level: 'state', year: 2022 });
    const { tileMap } = await getAllStatesSummary(2022, measure);
    for (const tile of tileMap.states) {
      const line = (await getStateDetail(tile.stateAbbr, 2022))!.measures.find((m) => m.key === measure)!;
      assert.equal(line.formattedValue, tile.formattedValue, `${tile.stateAbbr} ${measure}`);
      assert.ok(csv.includes(`,${tile.stateAbbr},,2022,${tile.value ?? ''},${tile.formattedValue.includes(',') ? '' : tile.formattedValue}`), `${tile.stateAbbr} ${measure}`);
    }
  }
});

test('a state that did not answer everything is not shown as 100%, and the legend still reads as a range', async () => {
  const { tileMap } = await getAllStatesSummary(2020, 'reporting_score');
  const shown = (abbr: string) => tileMap.states.find((s) => s.stateAbbr === abbr)!.formattedValue;
  assert.deepEqual([shown('ME'), shown('MT'), shown('ID')], ['100%', 'over 99%', '65%']);
  for (const { label } of tileMap.legend) assert.doesNotMatch(label, /over|under/, label);
});

test('rates of ballots from abroad leave out the offices whose counts are inconsistent', async () => {
  const njOffices = store.officesByStateYear.get('2024:NJ')!;
  const bergen = njOffices.find((o) => /^BERGEN/i.test(o.name))!;
  assert.ok(bergen.heldInState.has('abroad_returned'));
  // The rest of New Jersey's offices have under 80% of its voters, so the state has no rate.
  const njRate = computeStateMetric(store, 'NJ', 2024, 'uocava_rejection_rate');
  assert.deepEqual([njRate.value, njRate.missing], [null, 'few_counties']);
  assert.ok(njRate.coverage > 0.5 && njRate.coverage < MIN_COVERAGE);
  // The county's page has no such rate, so there is nothing to mark on it.
  assert.doesNotMatch(JSON.stringify((await getCountyDetail(bergen.countyFips!, 2024))!.heldBack ?? {}), /abroad|overseas/);

  const flOffices = store.officesByStateYear.get('2024:FL')!;
  const flHeld = flOffices.filter((o) => o.heldInState.has('abroad_returned') || o.heldInState.has('abroad_rejected'));
  assert.ok(flHeld.length > 0, 'FL 2024 should have held-back abroad counts');
  const flKept = flOffices.filter((o) => whyUnusable(o, 'uocava_rejection_rate', o.heldInState, o.rejected, { notApplicable: o.notApplicable, notAvailable: o.notAvailable }) === null);
  const flRate = computeStateMetric(store, 'FL', 2024, 'uocava_rejection_rate');
  assert.ok(flRate.value !== null && flRate.coverage >= MIN_COVERAGE && flRate.coverage < 1);
  assert.equal(flRate.denominator, flKept.reduce((sum, o) => sum + (o.abroadReturned ?? 0), 0));
});

test('"Higher than most" means the same on a district page', async () => {
  const wyoming = (await getDistrictDetail('WY', 'at-large', 2024))!;
  const mail = wyoming.measures.find((m) => m.key === 'mail_rejection_rate')!;
  assert.equal(mail.value, computeStateMetric(store, 'WY', 2024, 'mail_rejection_rate').value);
});

test('the answer on paper to check counts the same paperless offices as the finding about them', () => {
  const { allRows, standaloneTotal, hybridTotal } = buildDreAuditSummary(store);
  assert.ok(standaloneTotal > 0 && hybridTotal > 0);
  for (const row of allRows) {
    const { paper } = auditabilityFor(store, store.equipmentYear, row.stateAbbr);
    const count = (answer: RegExp) => Number(paper.match(answer)?.slice(1).find(Boolean)?.replace(',', '') ?? 0);
    assert.equal(count(/^Not for every vote\. In (?:all ([\d,]+)|([\d,]+) of)/), row.verifiedStandalone, row.stateAbbr);
    if (!row.verifiedStandalone) assert.equal(count(/^For most votes\. In (?:all ([\d,]+)|([\d,]+) of)/), row.verifiedHybrid, row.stateAbbr);
  }
});
