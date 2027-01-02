// Mistakes that people testing the site found. Each test keeps one of them from coming back.

import test from 'node:test';
import assert from 'node:assert/strict';
import { cleanNumeric, computeQuantiles } from './analytics.js';
import { computeStateMetric, getMetricFromCounty, MEASURE_SPECS, metricsByState } from './core-store.js';
import { percent } from '../percent.js';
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
import { REPEATS_LEFT_OUT, statesHighByRepeats } from './repeat-ballots.js';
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

test('no topic page repeats those labels, every summary says who wrote it, and every panel answers a question', async () => {
  for (const { slug } of TOPICS) {
    const topic = await getTopicDetail(slug);
    if (!topic) continue;
    assert.doesNotMatch(JSON.stringify(topic), /\b(pro|anti)-vot/i, slug);
    for (const c of topic.lawsAndCourts.courtCases) assert.equal(Boolean(c.summary), Boolean(c.summaryBy), c.caseName);
    for (const panel of topic.panels) assert.match(panel.heading, /\?$/, `${slug}: ${panel.id}`);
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
  assert.match(now.peerGroupLabel!, /very large urban/);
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

test('the money page gives each state its own typical spending, and says that they count different costs', async () => {
  const money = (await getTopicDetail('money'))!;
  const bars = money.panels.find((p) => p.id === 'state-spending')!.bars!;
  const [most, least] = [bars[0]!, bars.at(-1)!];
  assert.ok(bars.length > 1 && most.value > least.value);
  for (const text of [money.plainIntro, money.kpis[0]!.value]) {
    assert.ok(text.includes(most.formatted) && text.includes(least.formatted), text);
  }
  assert.match(money.plainIntro, /Each state counts different costs/);
  assert.ok(money.about.limitations.some((l) => /Smaller counties typically spend more per voter/i.test(l)));
});

test('only a real license column is called one', async () => {
  assert.equal((await getTableDetail('covi-raw-statutory-1996-2024'))?.hasLicenseColumn, true);
  assert.equal((await getTableDetail('timeseries'))?.hasLicenseColumn, false);
});

test('every rule change names the law or record behind it, and links to it', async () => {
  const listed = (await getTopicDetail('laws'))!.lawsAndCourts.lawEvents;
  const onPage = (await getStateDetail('VA', 2024))!.changeLog.filter((c) => c.category === 'law');
  assert.ok(listed.length > 0 && onPage.length > 0);
  for (const { source } of [...listed, ...onPage]) {
    assert.ok(source && source.name);
    assert.match(source.url, /^https?:\/\/[^/]+\./);
  }
});

test('the tribal land list says how small the land can be and which states have no number', async () => {
  const page = (await getTopicDetail('equal-access'))!;
  const panel = page.panels.find((p) => p.id === 'tribal-land')!;
  const counts = panel.table!.rows.map((r) => r.slice(1).map((cell) => Number(cell.sort)));
  const total = counts.reduce((sum, [any]) => sum + any!, 0);
  for (const [any, atLeastOne, half] of counts) assert.ok(any! >= atLeastOne! && atLeastOne! >= half!);
  const tile = page.kpis.find((k) => k.label === 'Counties with tribal land')!;
  assert.equal(tile.value, total.toLocaleString('en-US'));
  const underOnePct = total - counts.reduce((sum, [, atLeastOne]) => sum + atLeastOne!, 0);
  assert.match(
    panel.text!,
    new RegExp(`In ${underOnePct.toLocaleString('en-US')} of the ${total.toLocaleString('en-US')} counties`),
  );
  // Alaska is one office in the survey, so none of its boroughs is in the county records.
  assert.match(panel.note!, /States with no tribal land aren't shown\./);
  assert.match(panel.note!, /Alaska isn't listed, because it reports as one office for the whole state\./);

  const langKpi = page.kpis.find((k) => k.label === 'Named languages covered')!;
  const langPanel = page.panels.find((p) => p.id === 'languages')!;
  const langMatch = langPanel.note!.match(/^(\d+) of the (\d+) named languages appear above.*The other (\d+) named languages?/);
  assert.ok(langMatch, `unexpected language note: ${langPanel.note}`);
  assert.equal(langMatch![2], langKpi.value);
  assert.equal(Number(langMatch![1]) + Number(langMatch![3]), Number(langKpi.value));

  const county = (await getCountyDetail('06073', 2024))!;
  assert.match(county.localContext.find((f) => f.label === 'Tribal land')!.value, /^\d+% of the land$/);
});

test('the voter list headline does not suggest that leaving ERIC came first', async () => {
  const eric = (await getFindingsList()).find((f) => f.id.startsWith('pattern-eric'));
  if (eric) assert.match(eric.title, /already taking more|about as many|fewer/);
});

test('a sudden fall in polling places comes with a caution', async () => {
  const banks = (await getCountyDetail('13011', 2024))!;
  assert.match((banks.unknowns ?? []).join(' '), /reported 1 polling place in 2024, down from 6 in 2020/);
});

test('Michigan in 2024: typical among states once such ballots are left out, and county repeat rates use (N - R) / (D - R)', async () => {
  const michigan = (await getStateDetail('MI', 2024))!;
  const m = michigan.measures.find((x) => x.key === 'mail_rejection_rate')!;
  assert.equal(m.status, 'higher');
  assert.equal(m.onlyByRepeats, true);
  assert.match(m.plainSentence, /Of these [\d,]+ rejected ballots, [\d,]+ were from voters who already had another ballot accepted\./);
  assert.ok(michigan.summarySentence.includes(REPEATS_LEFT_OUT));
  assert.match(await statesHighByRepeats(await getCoreStore(), 2024), /the share rejected would be typical in .*Michigan \(about 1\.1 in every 100, not 3\.1\)/);

  // Kent County DE (10001): (531 - 364) / (5485 - 364) = 3.26% ("about 3.3 in every 100", not old 3.04%).
  const kent = (await getCountyDetail('10001', 2024))!;
  const kentMail = kent.measures.find((x) => x.key === 'mail_rejection_rate')!;
  assert.equal(kentMail.onlyByRepeats, true);
  assert.match(kentMail.plainSentence, /Without those, about 3\.3 in every 100 were rejected\.$/);
  assert.match(kent.summarySentence, /typical .* on the \d+ other measures we could compare\. Here we leave out the rate of rejected mail ballots\./);

  // Dallas County TX (48113): (2567 - 1286) / (34035 - 1286) = 3.91% ("about 3.9 in every 100"), still higher without repeats.
  const dallas = (await getCountyDetail('48113', 2024))!;
  const dallasMail = dallas.measures.find((x) => x.key === 'mail_rejection_rate')!;
  assert.equal(dallasMail.onlyByRepeats, undefined);
  assert.match(dallasMail.plainSentence, /Without those, about 3\.9 in every 100 were rejected\.$/);

  // Albany County NY 2010 (36001): C9n (445) > C9a (429) must fail closed, never clamp or mention repeats.
  const albany = (await getCountyDetail('36001', 2010))!;
  const albanyMail = albany.measures.find((x) => x.key === 'mail_rejection_rate')!;
  assert.doesNotMatch(albanyMail.plainSentence, /already had another ballot accepted/);

  // R2 Finding 1: Henderson County TX (48213, 2024) rests on an unusual count — must fail closed and preserve trailing " See why." link.
  const henderson = (await getCountyDetail('48213', 2024))!;
  const hendersonMail = henderson.measures.find((x) => x.key === 'mail_rejection_rate')!;
  assert.equal(hendersonMail.usesUnusual, true);
  assert.ok(hendersonMail.plainSentence.endsWith(' See why.'));
  assert.doesNotMatch(hendersonMail.plainSentence, /already had another ballot accepted/);

  // R2 Finding 2: ME and DC in 2024 format rates per-100 next to the typical state — "Without those" stays on base 100 (never switches to per-1,000).
  const maine = (await getStateDetail('ME', 2024))!;
  const maineMail = maine.measures.find((x) => x.key === 'mail_rejection_rate')!;
  assert.match(maineMail.plainSentence, /Without those, about 0\.1 in every 100 were rejected\.$/);

  const dc = (await getStateDetail('DC', 2024))!;
  const dcMail = dc.measures.find((x) => x.key === 'mail_rejection_rate')!;
  assert.match(dcMail.plainSentence, /Without those, about 0\.6 in every 100 were rejected\.$/);

  // R3-MAJOR: Washington County NY (36115, 2020) formats per-1,000 — "Without those" stays on base 1,000 (never jumps back to per-100).
  const wash2020 = (await getCountyDetail('36115', 2020))!;
  const washMail = wash2020.measures.find((x) => x.key === 'mail_rejection_rate')!;
  assert.match(washMail.plainSentence, /About 6 in every 1,000 .* Without those, about 0\.9 in every 1,000 were rejected\.$/);
});

test('a number from a survey of few people says so, and no state is ranked on rough or small-sample survey estimates', async () => {
  const [vt, vt2020, nd, az, ut, wa, al, access, expGap] = await Promise.all([
    getStateDetail('VT', 2024),
    getStateDetail('VT', 2020),
    getStateDetail('ND', 2024),
    getStateDetail('AZ', 2024),
    getStateDetail('UT', 2024),
    getStateDetail('WA', 2024),
    getStateDetail('AL', 2024),
    getTopicDetail('equal-access'),
    getExploreData({ measure: 'disability_turnout_gap', level: 'state', year: 2024 }),
  ]);
  const measure = (s: NonNullable<typeof vt>, key: string) => s.measures.find((m) => m.key === key)!;

  // Disability turnout gap: margin, unranked, IQR cleared, explicit-subject earlier-year phrasing
  const gap = measure(vt!, 'disability_turnout_gap');
  assert.ok(gap.value !== null && gap.peerMedian !== null, 'the number and the typical state stay');
  assert.deepEqual([gap.status, gap.statusLabel, gap.peerP25, gap.peerP75], ['no_comparison', 'Too rough to compare', null, null]);
  assert.match(
    gap.plainSentence,
    /This state's estimate rests on survey answers about 144 people with disabilities\. Our 95% margin is 9\.5 points \(a little wider in practice because the survey picks whole households in sampled neighborhoods\), so the real gap is likely between 21\.0 and 40\.0 points lower\. In earlier presidential elections, turnout for people with disabilities was [\d.]+ points (lower|higher) in 2008, .* in 2020\.$/,
  );
  assert.match(
    measure(nd!, 'disability_turnout_gap').plainSentence,
    /Our 95% margin is 10\.6 points \(a little wider in practice because the survey picks whole households in sampled neighborhoods\), so there may be no gap: turnout could be up to 21\.2 points lower\./,
  );
  assert.match(
    measure(az!, 'disability_turnout_gap').plainSentence,
    /Our 95% margin is 9\.9 points \(a little wider in practice because the survey picks whole households in sampled neighborhoods\), so there may be no gap: turnout could be between 14\.8 points higher and 5\.0 points lower\./,
  );

  // Equal Access topic page: no ranked choropleth, honest intro, alphabetical state-by-state panel with prior year
  assert.equal(access!.tileMap, null, 'equal-access must not draw a quartile-ranked choropleth');
  assert.match(
    access!.plainIntro,
    /states with a number, counting D\.C\..*rough estimate, .* In half the states it moved by [\d.]+ points or more from 2020 to 2024\.$/,
  );
  assert.doesNotMatch(access!.plainIntro, /states we can compare/);
  const gapPanel = access!.panels.find((p) => p.id === 'disability-gap')!;
  assert.equal(gapPanel.heading, 'How large is the turnout gap for people with disabilities in each state?');
  assert.ok(gapPanel.table!.rows.length >= 45, 'lists all states alphabetically rather than a top-10 leaderboard');
  assert.equal(gapPanel.table!.rows[0]![0]!.text, 'Alabama');
  assert.ok(gapPanel.table!.columns.includes('2020 gap'));
  const hasStateGapTable = (await getCoreStore()).catalog.tableMap.has('disability-turnout-state');
  if (hasStateGapTable) {
    assert.equal(gapPanel.table!.rows.length, 51, 'includes all 50 states and D.C., Alaska included');
    assert.ok(gapPanel.table!.rows.some((r) => r[0]!.text === 'Alaska'));
    assert.match(
      gapPanel.note!,
      /“Give or take” is a 95% margin worked out from the survey’s sample: the real gap is likely that close to the number\. In 25 of the 51 states, counting D\.C\., the margin is as large as the gap or larger, so there may be no gap\. The survey picks whole households in sampled neighborhoods, which makes the real margin a little wider\./,
    );
    assert.doesNotMatch(gapPanel.note!, /Alaska/);
    const ak = (await getStateDetail('AK', 2024))!;
    const akGap = measure(ak, 'disability_turnout_gap');
    assert.ok(akGap.value !== null, 'Alaska has a 2024 disability turnout gap');
    assert.match(
      akGap.plainSentence,
      /This state's estimate rests on survey answers about [\d,]+ people with disabilities\. Our 95% margin is [\d.]+ points \(a little wider in practice because the survey picks whole households in sampled neighborhoods\),/,
    );
  } else {
    assert.match(
      gapPanel.note!,
      /“Give or take” is a 95% margin worked out from the survey’s sample: the real gap is likely that close to the number\. In 25 of the 50 states, counting D\.C\., the margin is as large as the gap or larger, so there may be no gap\. The survey picks whole households in sampled neighborhoods, which makes the real margin a little wider\. Alaska isn't listed\. The survey covers it, but our table goes by county, and elections there aren't run by county\./,
    );
  }

  // Explore defaults to alphabetical sort and neutral tiles for disability_turnout_gap
  assert.equal(expGap.sortBy, 'name');
  assert.equal(expGap.sortDir, 'asc');
  assert.equal(expGap.rows[0]!.stateName, 'Alabama');
  assert.ok(expGap.stateMap.filter((s) => s.value !== null).every((s) => s.level === 0 && s.statusLabel === 'Too rough to compare'));

  // Wait times: small-n states (< 100 in-person answers) get no_comparison; normal states still compare
  for (const small of [ut!, wa!]) {
    const w = measure(small, 'wait_minutes');
    assert.deepEqual([w.status, w.statusLabel, w.peerP25, w.peerP75], ['no_comparison', 'Too few answers to compare', null, null]);
    assert.match(w.plainSentence, /This rests on the answers of \d+ people who voted in person\.$/);
  }
  const alWait = measure(al!, 'wait_minutes');
  assert.notEqual(alWait.status, 'no_comparison');
  assert.match(alWait.plainSentence, /This rests on the answers of \d+ people who voted in person\.$/);

  // Pre-2024 years never say "fewer than 30 voters answered"
  const allegheny = (await getCountyDetail('42003', 2020))!.measures.find((m) => m.key === 'wait_minutes')!;
  for (const wait of [measure(vt2020!, 'wait_minutes'), allegheny]) {
    assert.equal(wait.plainSentence, 'We have no number from any state for 2020.');
  }
});

test('the ways to mark a ballot read as one sentence each, and none that exists is 0%', async () => {
  const { markingMethods } = (await getTopicDetail('machines'))!.equipmentBreakdown!;
  assert.ok(markingMethods.length > 3);
  for (const m of markingMethods) {
    assert.match(m.label, /^[A-Z][^A-Z]*$/, m.label);
    assert.ok(m.count > 0 && !/^0\.0%/.test(percent(m.sharePct / 100, 1)), `${m.label}: ${m.sharePct}`);
  }
});
