import test from 'node:test';
import assert from 'node:assert/strict';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { MeasureList } from '../client/components/PlaceSections.js';
import { findStates } from '../places.js';
import { datasetLayer } from './catalog.js';
import type { CountyDetailResponse } from './types.js';
import {
  exportExploreCsv,
  exportFindingCsv,
  getAllStatesSummary,
  getCountyDetail,
  getExploreData,
  getFindingById,
  getHomeSummary,
  getMethodPayload,
  getQuestionDetail,
  getStateDetail,
  getTopicDetail,
  getTownDetail,
  getWaitTimesPayload,
  searchAll,
} from './data-service.js';

test('County context shows official 2026 lists separately from the election survey', async () => {
  const fairfax = await getCountyDetail('51059', 2024);
  assert.ok(fairfax);
  assert.equal(fairfax.registryPollingSiteCount, 230);
  assert.equal(fairfax.registryAdaAccessibleShare, 0.995652173913);
  assert.equal(fairfax.localContext.find((f) => f.label === 'Polling places in official 2026 list')?.value, '230');
  const accessible = fairfax.localContext.find((f) => f.label === 'Virginia polling places marked wheelchair-accessible');
  assert.equal(accessible?.value, '99.6%');
  assert.match(accessible.detail, /2026/);

  const dc = await getCountyDetail('11001', 2024);
  assert.equal(dc?.registryDropboxCount, 55);
  assert.equal(dc.registryEarlyVoteSiteCount, 75);
  assert.equal(dc.localContext.find((f) => f.label === 'Ballot drop boxes in official 2026 list')?.value, '55');
  assert.equal(dc.localContext.find((f) => f.label === 'Early-voting sites in official 2026 list')?.value, '75');

  const access = await getTopicDetail('equal-access');
  const polling = await getTopicDetail('polling-places');
  assert.ok(access?.about.limitations.some((s) => /national/.test(s) && /Virginia/.test(s) && /133/.test(s) && /2026/.test(s)));
  assert.match([...polling!.about.sources, ...polling!.about.limitations].join(' '), /official 2026 lists/i);
});

test('Only a visible city count gets a city warning, including on historical county pages', async () => {
  const milwaukee = await getCountyDetail('55079', 2024);
  assert.ok(milwaukee);
  assert.equal(milwaukee.registryPollingSiteCount, 187);
  const sites = milwaukee.localContext.find((f) => f.label === 'Polling places in official 2026 list');
  assert.equal(sites?.value, '187');
  assert.match(sites.detail, /city of Milwaukee/i);
  assert.match(sites.detail, /saved.*Dec(?:ember)? 24, 2026/i);
  assert.ok(milwaukee.unknowns?.some((s) => /only.*Milwaukee.*Milwaukee County/.test(s)));

  for (const [fips, year] of [['55079', 2020], ['55079', 2022], ['25025', 2020], ['25025', 2024]] as const) {
    const county = await getCountyDetail(fips, year);
    assert.equal(county?.year, year);
    assert.equal(county.registryIsPartialCountyFeed, false);
    assert.equal(county.registryCoveredJurisdictionName, null);
    assert.equal(county.localContext.some((f) => /2026|wheelchair-accessible/.test(f.label)), false);
    assert.doesNotMatch(county.unknowns!.join(' '), /registry feeds|2026 list/i);
  }
});

test('Show the numbers and the county note agree on exclusions in Greater Bridgeport and skips in Cook County', async () => {
  const showNumbers = (county: CountyDetailResponse) => renderToStaticMarkup(
    createElement(MemoryRouter, null, createElement(MeasureList, {
      measures: county.measures, showNumbers: true, typicalLabel: 'Typical similar county',
      view: { level: 'county', state: county.stateAbbr, year: county.year },
    })),
  );
  const bridgeport = await getCountyDetail('09120', 2024);
  assert.equal(bridgeport?.countyRollupCompletenessTier, 'partial_intra_county');
  const stratford = bridgeport.constituentVcus?.find((v) => v.canonicalGeoId === '0900174190');
  assert.ok(stratford?.heldBack?.counts.includes('registered'));
  assert.match(bridgeport.unknowns!.join(' '), /Every local office inside Greater Bridgeport Planning Region is on the federal file, but some of their answers are missing, or left out because we found them wrong/);
  assert.doesNotMatch(bridgeport.unknowns!.join(' '), /skipped individual survey questions/);
  const excluded = showNumbers(bridgeport);
  assert.match(excluded, /some offices’ answers are missing or left out/);
  assert.doesNotMatch(excluded, /some offices left questions blank/);

  const cook = await getCountyDetail('17031', 2024);
  assert.equal(cook?.countyRollupCompletenessTier, 'partial_intra_county');
  assert.ok(cook.unknowns?.includes('Every local office inside Cook County is on the federal file, but some left questions blank.'));
  const skipped = showNumbers(cook);
  assert.match(skipped, /some offices left questions blank/);
  assert.doesNotMatch(skipped, /answers are missing or left out/);
});

test('mail question counts ballot-curing states accurately (33 states and D.C., not 0)', async () => {
  const mail = await getQuestionDetail('mail');
  assert.ok(mail);
  const cureKpi = mail.kpis.find((k) => k.label === 'States that let voters fix a problem');
  assert.ok(cureKpi);
  assert.equal(cureKpi.value, '33 states and D.C.');
});

test('longest waits are averages of enough voters, and every row says whose answers it shows', async () => {
  const { pastWaits, feeds } = await getWaitTimesPayload();
  assert.equal(pastWaits.longestCounties.length, 12);
  assert.ok(pastWaits.longestCounties.every((c) => c.answers >= pastWaits.minAnswers && /^Survey answers from \d+ in-person voters here$/.test(c.source)));
  assert.ok(pastWaits.countiesWithOwn < 100, 'only the largest counties have enough answers of their own');
  assert.ok(pastWaits.typicalMinutes !== null && pastWaits.typicalMinutes > 5 && pastWaits.typicalMinutes < 30);
  assert.ok(feeds.every((f) => (f.waitMinutes === null) === (f.waitSource === 'Too few survey answers')));
  // Burlington County NJ has two distinct feeds — their display labels must be distinguishable
  const burl = feeds.filter((f) => f.countyFips === '34005');
  assert.equal(burl.length, 2);
  assert.notEqual(burl[0]!.displayName, burl[1]!.displayName);
});

test('paperless DRE finding has complete 2016-2024 trend, accurate chart labels, and dedicated equipment CSV', async () => {
  const finding = await getFindingById('pattern-paperless-dre-audit-2024');
  assert.ok(finding);
  for (const yr of [2016, 2018, 2020, 2022, 2024]) {
    const pt = finding.series.find((s) => s.year === yr);
    assert.ok(pt && pt.value !== null, `expected non-null value for ${yr}`);
  }
  const trendCheck = finding.context.find((c) => c.id === 'trend');
  assert.ok(trendCheck);
  assert.equal(trendCheck.plainSummary.includes('No number'), false);
  // Root cause #1 & #2: chart must label the national series accurately & export equipment data
  assert.ok(finding.seriesLabel && !/2 states with reporting gaps/i.test(finding.seriesLabel));
  assert.equal(finding.csvExportUrl, '/api/findings/pattern-paperless-dre-audit-2024/export.csv');
  const csv = await exportFindingCsv('pattern-paperless-dre-audit-2024');
  assert.ok(csv);
  assert.ok(csv.csv.includes('eavs_paperless_dre'), 'equipment finding CSV should export paperless DRE columns');
});

test('Los Angeles County (06037) is bucketed as very large urban and formats rural share as <1%, not 88%', async () => {
  const la = await getCountyDetail('06037', 2024);
  assert.ok(la);
  assert.equal(la.peerGroupLabel, 'very large urban counties');
  assert.equal(la.formattedRuralPct, '0.9%');
});

test('ERIC finding headline reflects actual 2022-2024 trajectory rather than claiming divergence when gap narrowed', async () => {
  const eric = await getFindingById('pattern-eric-removals-2024');
  assert.ok(eric);
  const p22 = eric.groupComparison?.points.find((p) => p.year === 2022);
  const p24 = eric.groupComparison?.points.find((p) => p.year === 2024);
  assert.ok(p22 && p24 && p22.groupA !== null && p22.groupB !== null && p24.groupA !== null && p24.groupB !== null);
  const priorGap = Math.abs(p22.groupA - p22.groupB);
  const latestGap = Math.abs(p24.groupA - p24.groupB);
  if (latestGap < priorGap) {
    assert.equal(/\bdiverged\b/i.test(eric.title), false, `title should not claim "diverged": ${eric.title}`);
  }
});

test('provisional question KPI uses paired numerator/denominator matching the questions index', async () => {
  const [home, prov] = await Promise.all([getHomeSummary(), getQuestionDetail('provisional')]);
  assert.ok(prov);
  const provOverview = home.questions.find((q) => q.slug === 'provisional');
  const rateKpi = prov.kpis.find((k) => k.label === 'Rejected per 1,000 votes');
  assert.ok(provOverview && rateKpi);
  assert.ok(
    provOverview.headlineStat.startsWith(rateKpi.value),
    `overview "${provOverview.headlineStat}" should match question KPI "${rateKpi.value}"`,
  );
});

test('missing data question & finding exclude territories consistently (50 states + D.C.)', async () => {
  const [home, missing, finding] = await Promise.all([
    getHomeSummary(),
    getQuestionDetail('missing'),
    getFindingById('pattern-missing-reporting-2024'),
  ]);
  assert.ok(missing && finding);
  const below80Kpi = missing.kpis.find((k) => k.label === 'States below 80%');
  assert.ok(below80Kpi);
  assert.equal(below80Kpi.value, `${home.reportingSummary.statesBelow80} states`);
  assert.equal(finding.peerCount, 51);
  assert.equal(Math.round(finding.value! * 1000) / 10, home.reportingSummary.medianPct);
});

test('equipment question RLA count aligns with authorized-or-required statute panel and excludes territories from breakdown', async () => {
  const equip = await getQuestionDetail('equipment');
  assert.ok(equip);
  const rlaKpi = equip.kpis.find((k) => k.label === 'States that allow or require the strongest audits');
  assert.ok(rlaKpi);
  assert.equal(rlaKpi.value, '13 states');
  assert.ok(equip.equipmentBreakdown);
  // 6,373 total rows minus 5 territory rows = 6,368 jurisdictions in 50 states & D.C.
  assert.equal(equip.equipmentBreakdown.totalJurisdictions, 6368);
});

test('Explore hideErrata on TX 2024 mail rejections does not hide all Texas counties for a Harris UOCAVA erratum', async () => {
  const txMail = await getExploreData({
    measure: 'mail_rejection_rate',
    level: 'county',
    year: 2024,
    state: 'TX',
    hideErrata: true,
    pageSize: 50,
  });
  assert.ok(txMail.totalMatched >= 200, `expected >= 200 TX counties visible, got ${txMail.totalMatched}`);
});

test('exportExploreCsv exports all matched county rows (>3,000, never clamped to 200) and includes compareWith column', async () => {
  const exp = await exportExploreCsv({
    measure: 'mail_rejection_rate',
    compareWith: 'wait_minutes',
    level: 'county',
    year: 2024,
  });
  const lines = exp.csv.trim().split(/\r?\n/);
  assert.ok(lines.length > 3000, `expected >3000 county CSV lines, got ${lines.length}`);
  assert.ok(lines[0]!.includes('wait_minutes'), 'expected compareWith column in CSV header');
});

test('ExploreResponse carries typed compareWithUnit matching MEASURE_SPECS', async () => {
  const data = await getExploreData({
    measure: 'mail_rejection_rate',
    compareWith: 'wait_minutes',
    level: 'county',
    year: 2024,
  });
  assert.equal(data.compareWithUnit, 'minutes');
});

test('Alaska boroughs without 30 survey answers show the average wait for all of Alaska', async () => {
  const ak = await getCountyDetail('02170', 2024);
  assert.ok(ak, 'expected Matanuska-Susitna Borough (02170) to resolve instead of returning null');
  assert.equal(ak.stateAbbr, 'AK');
  const wait = ak.measures.find((m) => m.key === 'wait_minutes');
  const state = await getStateDetail('AK', 2024, 'wait_minutes');
  assert.ok(wait && wait.value !== null && wait.value === state?.measures.find((m) => m.key === 'wait_minutes')?.value);
  assert.match(wait.plainSentence, /voters in the whole state\.$/);
  assert.equal(wait.status, 'no_comparison', "a state's average is not compared with other counties");
  assert.match(ak.summarySentence, /Alaska reports to the federal survey as a whole/);
});

test('State changeLog sorts newest-first BEFORE slicing so recent 2020-2024 TX events appear', async () => {
  const tx = await getStateDetail('TX', 2024);
  assert.ok(tx);
  assert.ok(tx.changeLog.length > 0);
  const newestYear = Number(tx.changeLog[0]!.date.slice(0, 4));
  assert.ok(newestYear >= 2021, `expected newest TX changeLog event >= 2021, got ${tx.changeLog[0]!.date}`);
});

test('Mail findings and county profiles filter errata via erratumMatchesPlace (no Bell/Harris leak on Fort Bend)', async () => {
  const fortBendFinding = await getFindingById('mail-48157-2024');
  assert.ok(fortBendFinding);
  const joinedUnknowns = fortBendFinding.unknowns.join(' ');
  assert.equal(/Harris County/i.test(joinedUnknowns), false, 'Fort Bend mail finding must not show Harris UOCAVA erratum');
  assert.equal(/Bell County/i.test(joinedUnknowns), false, 'Fort Bend mail finding must not show Bell provisional erratum');

  const fortBendCounty = await getCountyDetail('48157', 2024);
  assert.ok(fortBendCounty);
  const countyErrataText = fortBendCounty.errata.map((e) => e.issue).join(' ');
  assert.equal(/Harris County/i.test(countyErrataText), false, 'Fort Bend county profile must not show Harris-only erratum');
});

test('State and County voting rules display plain-English labels with no raw snake_case tokens', async () => {
  const ca = await getStateDetail('CA', 2024);
  assert.ok(ca);
  for (const r of ca.rules) {
    assert.equal(/_/.test(r.value), false, `rule "${r.label}" should not expose raw snake_case value "${r.value}"`);
  }
});

test('Search prioritizes election acronym jargon (DRE) over partial county substring (Drew County)', async () => {
  const sr = await searchAll('DRE');
  assert.ok(sr.bestMatch, 'expected a bestMatch for DRE');
  assert.equal(sr.bestMatch.to, '/topics/machines', `expected /topics/machines, got ${sr.bestMatch.to}`);
});

test('Everyday searches find something, and the first result is about it', async () => {
  const cases: Array<[string, RegExp]> = [
    ['2026 turnout', /^\/topics\/votes/],
    ['wait times georgia', /^\/places\/ga$/],
    ['how long are the lines', /^\/topics\/polling-places/],
    ['why are mail ballots rejected', /^\/topics\/mail-voting/],
    ['voter id', /^\/places#states$/],
    ['texas voter id', /^\/places\/tx#rules-heading$/],
    ['paper ballots', /^\/topics\/machines/],
    ['audits', /^\/topics\/machines/],
    ['election results', /^\/topics\/votes#results-heading$/],
    ['cost of elections', /^\/topics\/money/],
    ['lawsuits', /^\/topics\/laws/],
    ['black voters', /^\/topics\/equal-access/],
    ['los angeles wait times', /^\/places\/ca\/06037$/],
    ['philadelphia mail ballots', /^\/places\/pa\/42101$/],
    ['download data', /^\/data$/],
    ['contact', /^\/about$/],
  ];
  for (const [query, to] of cases) assert.match((await searchAll(query)).bestMatch?.to ?? 'nothing', to, query);

  const rules = (await searchAll('texas drop boxes')).bestMatch;
  const texas = (await getStateDetail('TX'))!.rules.find((r) => r.label === 'Drop boxes')!;
  assert.ok(rules!.subtitle.includes(texas.value), `"${rules!.subtitle}" should give the page's "${texas.value}"`);
});

test('Alaska state overview surfaces all 30 boroughs instead of 0 counties and empty grid', async () => {
  const states = await getAllStatesSummary(2024);
  const akRow = states.states.find((s) => s.stateAbbr === 'AK');
  assert.ok(akRow && akRow.countyCount === 30, `expected 30 AK boroughs in states list, got ${akRow?.countyCount}`);

  const akDetail = await getStateDetail('AK', 2024, 'wait_minutes');
  assert.ok(akDetail);
  assert.equal(akDetail.kpis.countyCount, 30);
  assert.equal(akDetail.countyGrid.length, 30);
  const matSu = akDetail.countyGrid.find((c) => c.fips === '02170');
  assert.ok(matSu && matSu.value !== null, `expected a wait time for Mat-Su in the grid, got ${matSu?.formattedValue}`);
});

test('State court logs and Question law events have clean plain-English formatting and accurate topic filtering', async () => {
  const ct = await getStateDetail('CT', 2024);
  const ak = await getStateDetail('AK', 2024);
  assert.ok(ct && ak);
  for (const ev of [...ct.changeLog, ...ak.changeLog]) {
    assert.equal(ev.detail.trim().startsWith('·'), false, `changeLog detail must not start with stray dot: "${ev.detail}"`);
    assert.equal(/\b[a-z]+_[a-z]+\b/.test(ev.detail), false, `changeLog detail must not leak snake_case: "${ev.detail}"`);
  }

  const mailQ = await getQuestionDetail('mail');
  assert.ok(mailQ);
  for (const ev of mailQ.lawsAndCourts.lawEvents) {
    if (ev.policy.toLowerCase().includes('automatic')) {
      assert.equal(ev.value.includes('polls'), false, `mail_automatic event must not say "polls": "${ev.value}"`);
    }
  }

  const removalsQ = await getQuestionDetail('removals');
  assert.ok(removalsQ);
  assert.equal(
    removalsQ.lawsAndCourts.lawEvents.some((e) => /automatic mailings/i.test(e.policy)),
    false,
    'removals question must not include mail_automatic law events',
  );

  const equipQ = await getQuestionDetail('equipment');
  assert.ok(equipQ);
  assert.equal(
    equipQ.lawsAndCourts.lawEvents.some((e) => /citizenship|automatic registration/i.test(e.policy)),
    false,
    'equipment question must not include DPOC or automatic voter registration laws',
  );
});

test('Explore narrows availableYears per measure and snaps unsupported years cleanly', async () => {
  const wait = await getExploreData({ measure: 'wait_minutes', level: 'county', year: 2016 });
  assert.deepEqual(wait.availableYears, [2024]);
  assert.equal(wait.year, 2024);
  assert.ok(wait.reportedCount > 3000, `expected wait_minutes to snap to 2024 with >3,000 reported, got ${wait.reportedCount}`);

  const rep = await getExploreData({ measure: 'reporting_score', level: 'county', year: 2016 });
  assert.deepEqual(rep.availableYears, [2024, 2022, 2020]);
  assert.equal(rep.year, 2024);
  assert.ok(rep.reportedCount > 3000);
});

test('Paperless DRE pattern finding sets peerMedian to null instead of stale 2016 share', async () => {
  const dre = await getFindingById('pattern-paperless-dre-audit-2024');
  assert.ok(dre);
  assert.equal(dre.peerMedian, null, `expected null peerMedian for DRE pattern finding, got ${dre.peerMedian}`);
});

test('Pattern findings expose per-state small multiples including counter-examples', async () => {
  const eric = await getFindingById('pattern-eric-removals-2024');
  assert.ok(eric && eric.stateMultiples, 'ERIC pattern finding must include stateMultiples');
  assert.ok(eric.stateMultiples.items.length >= 20, `expected >=20 ERIC-history states, got ${eric.stateMultiples.items.length}`);
  const exited = eric.stateMultiples.items.filter((i) => i.eventYear !== null);
  const stayed = eric.stateMultiples.items.filter((i) => i.eventYear === null);
  assert.ok(exited.length >= 8, `expected >=8 exited states, got ${exited.length}`);
  assert.ok(stayed.length >= 15, `expected >=15 continuing ERIC states, got ${stayed.length}`);
  assert.ok(
    exited.some((i) => i.tag === 'FELL AFTER LEAVING'),
    'ERIC stateMultiples must honestly show exited states where removals fell',
  );
  const ericAbbrs = eric.stateMultiples.items.map((i) => i.stateAbbr);
  assert.equal(new Set(ericAbbrs).size, ericAbbrs.length, 'ERIC stateMultiples must not contain duplicate stateAbbr keys');
  assert.equal(ericAbbrs.filter((a) => a === 'VA').length, 1, 'Virginia must appear exactly once (as 2023 exited state)');
  assert.equal(ericAbbrs.includes('HI'), false, 'Post-2024 joiner HI must not be in 2024 continuing ERIC cohort');
  assert.equal(ericAbbrs.includes('NY'), false, 'Post-2024 joiner NY must not be in 2024 continuing ERIC cohort');

  const missing = await getFindingById('pattern-missing-reporting-2024');
  assert.ok(missing && missing.stateMultiples, 'Missing data finding must include stateMultiples');
  assert.equal(missing.stateMultiples.items.length, 17, 'expected 17 states below 80% in 2024');
  const missingAbbrs = missing.stateMultiples.items.map((i) => i.stateAbbr);
  assert.equal(new Set(missingAbbrs).size, missingAbbrs.length, 'Missing-data stateMultiples must have unique stateAbbr keys');
  for (const item of missing.stateMultiples.items) {
    assert.equal(item.points.length, 3, `expected 2020/2022/2024 series for ${item.stateAbbr}`);
  }
});

test('Places summary returns a 51-state national tileMap for any valid measure', async () => {
  const mailMap = await getAllStatesSummary(2024, 'mail_rejection_rate');
  assert.equal(mailMap.measureKey, 'mail_rejection_rate');
  assert.equal(mailMap.tileMap.states.length, 51);
  // Wave 1B cure_rej_bad withholds 151 counties across 17 states, leaving 36 states above the 80% coverage floor (46 pre-Wave-3B).
  assert.ok(mailMap.tileMap.states.filter((s) => s.value !== null).length >= 35);
});

test('County historical cycles include pre-2008 rows when present in Parquet', async () => {
  const fulton = await getCountyDetail('13121', 2024);
  assert.ok(fulton);
  assert.ok(
    fulton.history.some((h) => h.year <= 2006),
    `expected Fulton County history to include 2004/2006, got ${fulton.history.map((h) => h.year).join(',')}`,
  );
  assert.ok(fulton.changeLog.length > 0, 'expected county detail to carry state changeLog');
});



test('Finding checks can disagree, the counts match them, and background notes are never counted', async () => {
  const home = await getHomeSummary();
  assert.ok(home.findings.length > 0);
  for (const card of home.findings) {
    const f = await getFindingById(card.id);
    assert.ok(f);
    assert.equal(f.checksTotal, f.checks.length, `${f.id}: total must equal the checks listed`);
    assert.equal(f.checksAgree, f.checks.filter((c) => c.verdict === 'agrees').length, `${f.id}: agree count`);
    for (const c of f.checks) assert.equal(c.agrees, c.verdict === 'agrees', `${f.id}/${c.id}: verdict`);
    const checkIds = new Set(f.checks.map((c) => c.id));
    assert.equal(f.context.some((n) => checkIds.has(n.id)), false, `${f.id}: context must not repeat a check`);
    assert.ok(f.action.heading && f.action.body, `${f.id}: must say what a reader can do`);
  }
});

test('Finding titles and sentences are plain and end links stay inside known pages', async () => {
  const home = await getHomeSummary();
  for (const card of home.findings) {
    assert.doesNotMatch(`${card.title} ${card.plainSentence}`, /\b(peers?|EAVS|DRE|SPAE|MRP|NaN|undefined|null)\b/, card.id);
    const f = await getFindingById(card.id);
    assert.ok(f);
    for (const l of [...f.nextLinks.map((n) => n.to), ...f.action.links.map((a) => a.href)]) {
      assert.match(l, /^(\/(findings|questions|topics|data|places|explore|how-we-know|wait-times)|https:\/\/)/, `${f.id}: ${l}`);
    }
  }
});

test('Measure pickers list only years the data covers', async () => {
  const states = await getAllStatesSummary();
  const wait = states.measureOptions.find((o) => o.key === 'wait_minutes');
  const mail = states.measureOptions.find((o) => o.key === 'mail_rejection_rate');
  assert.ok(wait && mail);
  assert.ok(wait.years.length < mail.years.length);
  assert.ok(mail.years.every((y) => states.availableYears.includes(y)));
});

test('Data list takes layers, descriptions and columns from the catalog, never from table names', async () => {
  assert.equal(datasetLayer({ layer: 'linked' }), 'linked');
  assert.equal(datasetLayer({ tags: ['mail', 'layer:answers'] }), 'answers');
  assert.equal(datasetLayer({ tags: ['mail'] }), 'unlabeled');
  assert.equal(datasetLayer(undefined), 'unlabeled');

  const method = await getMethodPayload();
  assert.deepEqual(method.layerCounts.map((l) => l.layer), ['source', 'linked', 'answers']);
  for (const d of method.datasets) {
    assert.ok(d.description.length > 20, `${d.alias}: description`);
    assert.ok(d.columnCount > 0, `${d.alias}: columns`);
  }
});

test('A state gets no number when its reporting counties hold under 80% of its voters, a note up to 85%, and nothing to say above that', async () => {
  const state = async (abbr: string, year: number, measure: string) =>
    (await getAllStatesSummary(year, measure)).tileMap.states.find((s) => s.stateAbbr === abbr)!;
  // Four of Utah's 29 counties reported both voter-list numbers for 2024, and ones with 62% of its voters both mail numbers.
  for (const measure of ['purge_rate', 'mail_rejection_rate']) {
    const utah = await state('UT', 2024, measure);
    assert.deepEqual([utah.value, utah.level, utah.partialCoverage], [null, 0, null], measure);
    assert.equal(utah.formattedValue, 'Not enough counties reported to show a state rate');
  }
  const arizona = await state('AZ', 2024, 'mail_rejection_rate');
  assert.ok(arizona.value !== null && arizona.partialCoverage! >= 0.8 && arizona.partialCoverage! < 0.85);
  // Two Wisconsin cities have codes that look like a whole state's. The rest cover enough to say nothing.
  const wiUocava = await state('WI', 2022, 'uocava_rejection_rate');
  assert.ok(wiUocava.value !== null && wiUocava.partialCoverage === null);
});

test("A state's ratios add up its counties, so the largest count as much as their voters", async () => {
  const line = async (abbr: string, key: string) => (await getStateDetail(abbr, 2024))!.measures.find((m) => m.key === key)!;
  // Texas has many small counties with few voters per poll worker. New York City has more workers per voter than upstate.
  const [texas, newYork] = [await line('TX', 'voters_per_pollworker'), await line('NY', 'voters_per_pollworker')];
  assert.ok(Math.abs(texas.value! - 254) < 1 && Math.abs(newYork.value! - 88.3) < 0.5, `${texas.value} ${newYork.value}`);
  assert.equal(texas.value, texas.numerator! / texas.denominator!);
  const middle = (m: typeof texas) => Number(m.data!.find((l) => l.label === 'Middle county')!.value);
  assert.deepEqual([middle(texas), middle(newYork)], [168, 123]);
  assert.equal(texas.spread!.label, 'Typical county range (middle half of offices)');
  assert.match(texas.data!.map((l) => l.label).join('|'), /Middle half of counties \(IQR\)/);
  assert.doesNotMatch(texas.plainSentence, /IQR|OMB/);
});

test('the table of rejected mail ballots says where most of them had another ballot accepted, as the county page does', async () => {
  const ask = { measure: 'mail_rejection_rate', year: 2024 } as const;
  const rowOf = async (level: 'county' | 'state', state: string, name: RegExp) => {
    const data = await getExploreData({ ...ask, level, state, pageSize: 200 });
    return { data, row: data.rows.find((r) => name.test(r.name))! };
  };
  const { row: kent } = await rowOf('county', 'DE', /^Kent/);
  const page = (await getCountyDetail('10001', 2024))!.measures.find((m) => m.key === ask.measure)!;
  assert.equal(kent.repeatNote, 'Without 364 ballots from voters who already had another ballot accepted: 3.26%, typical');
  assert.match(page.plainSentence, /364 were from voters who already had another ballot accepted\. Without those, about 3\.3 in every 100/);
  const { data, row: michigan } = await rowOf('state', 'MI', /^Michigan/);
  assert.match(michigan.repeatNote!, /: 1\.13%, typical$/);
  assert.match(data.stateMapNote!, /would be typical in Michigan/);
  assert.match((await getAllStatesSummary(2024, ask.measure)).tileMap.note!, /would be typical in Michigan/);

  const other = await getExploreData({ measure: 'purge_rate', level: 'state', year: 2024 });
  assert.ok(other.rows.every((r) => !('repeatNote' in r)) && !other.stateMapNote, 'only on rejected mail ballots');
  const column = 'rejected_because_another_ballot_was_accepted';
  const lines = (await exportExploreCsv({ ...ask, level: 'state', state: 'MI' })).csv.trim().split(/\r?\n/);
  assert.ok(lines[0]!.endsWith(column) && lines[1]!.endsWith(',40419'));
  assert.doesNotMatch((await exportExploreCsv({ measure: 'purge_rate', level: 'state' })).csv, new RegExp(column));
});

test('getExploreData keeps the asked level and names the levels that have numbers', async () => {
  const turnout = await getExploreData({ measure: 'turnout_rate', level: 'county', year: 2024 });
  assert.equal(turnout.level, 'county');
  assert.equal(turnout.reportedCount, 0);
  assert.deepEqual(turnout.otherLevels.map((l) => l.level), ['state']);

  const georgiaTowns = await getExploreData({ measure: 'mail_rejection_rate', level: 'town', state: 'GA', year: 2024 });
  assert.equal(georgiaTowns.totalMatched, 0);
  assert.deepEqual(georgiaTowns.otherLevels.map((l) => l.level), ['county', 'state']);

  const counties = await getExploreData({ measure: 'mail_rejection_rate', level: 'county', year: 2024 });
  assert.deepEqual(counties.otherLevels, []);

  const noSuchYear = await getExploreData({ measure: 'voters_per_polling_place', level: 'town', year: 2022 });
  assert.equal(noSuchYear.year, 2022);
  assert.deepEqual(noSuchYear.otherLevels, [], 'Counties have this for 2024, not 2022');
});

test('A city or town page compares a place with its own state, and knows its county', async () => {
  const boston = (await getTownDetail('2502507000'))!;
  assert.equal(boston.stateAbbr, 'MA');
  assert.equal(boston.county?.fips, '25025');
  assert.ok(boston.canCompare && boston.officeCount > 300);
  const inExplore = (await getExploreData({ measure: 'mail_rejection_rate', level: 'town', state: 'MA', year: boston.year, q: 'Boston' })).rows.find(
    (r) => r.id === boston.id,
  )!;
  const mail = boston.measures.find((m) => m.key === 'mail_rejection_rate')!;
  assert.deepEqual([mail.value, mail.status, mail.peerMedian], [inExplore.value, inExplore.status, inExplore.peerMedian]);

  // The ids work in any case, because saved files have lowercase names.
  const milwaukee = (await getTownDetail('wi_53000'))!;
  assert.equal(milwaukee.county?.fips, '55079');
  assert.equal(milwaukee.county?.crossesCountyLines, true);

  // Only a few Illinois cities report on their own, so there is nothing fair to compare Chicago with.
  const chicago = (await getTownDetail('1714000000'))!;
  assert.equal(chicago.canCompare, false);
  assert.ok(chicago.measures.every((m) => m.status !== 'higher' && m.status !== 'lower'));

  const burlington = (await getTownDetail('5000710675'))!;
  assert.ok(burlington.registeredVoters !== null);
  assert.equal(burlington.year, burlington.availableYears[0]);
  assert.equal(await getTownDetail('nowhere'), null);
});

test('Sentences link the states they name, not counties or cities that share the name', () => {
  const linked = (text: string, except?: string) => findStates(text, except).flatMap((p) => p.stateAbbr ?? []);
  assert.deepEqual(linked('West Virginia and Virginia left; Virginia came back.'), ['WV', 'VA']);
  assert.deepEqual(linked('Washington County, Utah and Kansas City, Missouri'), ['UT', 'MO']);
  assert.deepEqual(linked('Washington, D.C. and New York City'), []);
  assert.deepEqual(linked('Texas and Ohio', 'TX'), ['OH']);
  assert.equal(findStates('In Ohio, 2024').map((p) => p.text).join(''), 'In Ohio, 2024');
});

test('Explore marks a number that rests on an unusual one, in the table and in the download', async () => {
  const params = { measure: 'mail_rejection_rate', level: 'county' as const, year: 2024 };
  const marked = new Set<string>();
  for (let page = 1, pages = 1; page <= pages; page++) {
    const data = await getExploreData({ ...params, page, pageSize: 200 });
    pages = Math.ceil(data.totalMatched / data.pageSize);
    for (const r of data.rows) if (r.usesUnusual) marked.add(r.id);
  }
  const lines = (await exportExploreCsv(params)).csv.trim().split('\n');
  assert.match(lines[0]!, /uses_unusual_number/);
  const { getCountyDetail: county } = await import('./data-service.js');
  assert.ok(marked.size > 0, 'the check must look at something');
  assert.ok(marked.size < 300, `${marked.size}: a mark on most places says nothing`);
  for (const id of [...marked].slice(0, 5)) assert.ok((await county(id, 2024))!.unusual, `${id} says so on its own page too`);
});

test('Explore hideErrata=true keeps Maine 2024 visible across state, county, and town levels despite filled_in pre-fills', async () => {
  for (const measure of ['reporting_score', 'mail_rejection_rate', 'uocava_rejection_rate'] as const) {
    const states = await getExploreData({
      measure,
      level: 'state',
      year: 2024,
      state: 'ME',
      hideErrata: true,
    });
    assert.ok(
      states.rows.some((r) => r.id === 'ME' && !r.hasErrata),
      `ME 2024 must remain visible under hideErrata=true for state ${measure}`,
    );
  }

  const meCounties = await getExploreData({
    measure: 'reporting_score',
    level: 'county',
    year: 2024,
    state: 'ME',
    hideErrata: true,
    pageSize: 50,
  });
  assert.equal(meCounties.totalMatched, 16, 'all 16 Maine counties must remain visible under hideErrata=true');
  assert.ok(meCounties.rows.every((r) => !r.hasErrata));

  const meTowns = await getExploreData({
    measure: 'reporting_score',
    level: 'town',
    year: 2024,
    state: 'ME',
    hideErrata: true,
    pageSize: 50,
  });
  assert.ok(meTowns.totalMatched >= 400, `expected >= 400 Maine towns visible under hideErrata=true, got ${meTowns.totalMatched}`);

  const meDetail = (await getStateDetail('ME', 2024, 'reporting_score'))!;
  assert.ok(meDetail.errata.some((e) => e.marks === 'filled_in'), 'filled_in notes remain visible in KnownErrors');
  assert.ok(
    meDetail.countyGrid.some((tile) => !tile.hasErrata),
    'Maine county grid tiles must not all be flagged hasErrata by filled_in pre-fills',
  );
});
