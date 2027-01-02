import assert from 'node:assert/strict';
import test from 'node:test';
import { computeStateMetric, getMetricFromCounty, getMetricFromVcu } from './core-store.js';
import { getAllStatesSummary, getCoreStore, getCountyDetail, getDistrictDetail, getExploreData, getStateDetail, getTownDetail, readOffices } from './data-service.js';
import { INCONSISTENT, splitMark } from '../inconsistent.js';
import { loadChanges, mergeChanges, unansweredCounts } from './changed-numbers.js';
import type { StateMeasureCompare, TownDetailResponse } from './types.js';
import { readTownDetail } from '../client/api.js';
import { describe, loadUnusual, notInSummary, ofOffice, tellUnusual } from './unusual-numbers.js';
import { filesNamed } from './compared.js';
import { evidenceFor, evidenceInBrief } from './erratum-parts.js';
import { officialCountExample } from './official-count-example.js';
import { exportPostReleaseReviewsCsv } from './post-release-reviews.js';
import { COUNT_WORDS, hasExcludedLocalAnswers, HELD_BACK, heldBackForCounty, heldBackForOffice, heldBackForState, heldBackForTown, LOCAL_SWAPS, localSwapsFromCorrections, officeCode, staysInOneCounty, unexplainedInState, withRatesOfState, type HeldCount } from './held-back.js';
import { errorsOfTown } from './known-errors.js';
import { kindOf, officeRow, type Missing } from './offices.js';
import { loadCorrections, loadErrata, loadOptionalParquetTable, loadParquetTable } from './sources.js';
import { loadCsvFile } from '../csv-data.js';

test('Every group of held-back numbers has a line in the known-error list, and points at real places', async () => {
  const errata = new Map(loadErrata().map((e) => [e.erratum_id, e]));
  const store = await getCoreStore();
  for (const rule of HELD_BACK) {
    const line = errata.get(rule.erratumId);
    assert.ok(line, `${rule.erratumId} is not in the known-error list`);
    assert.equal(line.state_abbr, rule.stateAbbr);
    assert.ok(line.years!.split(';').includes(String(rule.year)), rule.erratumId);
    if (!rule.counts.length) continue; // about a count that no page shows
    const isCounty = (id: string) => /^\d{5}$/.test(id);
    for (const fips of [...rule.countyTotals, ...rule.places.filter(isCounty)]) {
      if (fips.endsWith('000')) continue; // a whole territory, which has no county page
      if (rule.year === 2006 && rule.stateAbbr === 'CT') continue; // the counties that Connecticut has replaced since then
      if (fips === '51515') continue; // Bedford City, Virginia, part of Bedford County since 2013
      assert.ok(store.countyYearMap.get(`${rule.year}:${fips}`)?.heldBack, `${rule.erratumId}: no county ${fips}`);
    }
    for (const id of rule.places) {
      if (isCounty(id)) continue;
      const town = store.vcuByStateYear.get(`${rule.year}:${rule.stateAbbr}`)?.find((v) => v.canonicalGeoId === id);
      // A row that the survey gives no code has no page on the site.
      if (!town && id.includes('_NAME_')) continue;
      assert.ok(town?.heldBack, `${rule.erratumId}: no town ${id}`);
    }
  }
});

test('A mark waits for the next release only as long as the live table has the wrong number', async () => {
  if (process.env.DAD_REHEARSAL_DIR?.trim()) return; // Its tables are the next release's, and the site reads no waiting marks.
  const waiting = new Set(loadCsvFile('until_release/corrections.csv').map((line) => line.erratum_id));
  const errata = loadCsvFile('until_release/upstream_errata.csv');
  assert.deepEqual(new Set(errata.map((e) => e.erratum_id)), waiting);
  for (const { erratum_id, evidence_summary } of errata) {
    const offices = [...evidence_summary!.matchAll(/(\d{4})\|([A-Z]{2})\|(\w+): ([^)]*)/g)];
    assert.ok(offices.length, `${erratum_id} names no office and number`);
    for (const [, year, state, code, numbers] of offices) {
      const filed = [...numbers!.matchAll(/(\w+)=(-?[\d,]+)/g)].map((m) => [m[1]!, Number(m[2]!.replaceAll(',', ''))] as const);
      assert.ok(filed.length > 0, `${erratum_id} (${year}|${state}|${code}) names no column=number pair`);
      const live = await loadParquetTable('timeseries', ['Year', 'State_Abbr', 'FIPSCode', ...filed.map(([column]) => column)]);
      const row = live.find((r) => Number(r.Year) === Number(year) && r.State_Abbr === state && r.FIPSCode === code);
      for (const [column, number] of filed) {
        assert.equal(Number(row?.[column]), number, `${erratum_id}: the live table no longer has this number. Empty answers/assets/until_release.`);
      }
    }
  }
});

test('A place whose numbers another row held shows its own', async () => {
  // The survey build puts these back (sources/survey_moved_rows.csv). Each is close to the place's other years.
  for (const [id, year, low, high] of [['2300310565', 2012, 5000, 7000], ['5001161675', 2024, 5000, 6500]] as const) {
    const town = await getTownDetail(id, year);
    assert.ok(town!.registeredVoters! > low && town!.registeredVoters! < high, `${town!.name}: ${town!.registeredVoters}`);
    assert.equal(town!.heldBack, null);
  }
  const city = await getCountyDetail('29510', 2010);
  assert.ok(city!.registeredVoters! < 300_000);
});

test("A place shows the state's own count in place of a wrong one", async () => {
  const bristol = (await getTownDetail('5000109025', 2024))!;
  assert.equal(bristol.turnoutTotal, 2363);
  assert.match(bristol.heldBack!.note, /We use the state's own count of ballots/);
});

test('One problem with several counts is told once', () => {
  for (const [id, year, state] of [['04019', 2024, 'AZ'], ['17031', 2022, 'IL'], ['36061', 2012, 'NY']] as const) {
    const note = heldBackForCounty(year, state, id, 'The county')!.note;
    assert.equal(note.split("that conflict with other records.").length, 2, note);
  }
});

test('A state loses its total when the numbers in it are wrong', async () => {
  const ny = await getStateDetail('NY', 2016);
  assert.equal(ny?.kpis.registeredVoters, null);
  assert.match(ny!.heldBack!.note, /New York's total of registered voters/);
  const summary = await getAllStatesSummary(2016);
  assert.equal(summary.states.find((s) => s.stateAbbr === 'NY')?.registeredVoters, null);
});

test('A state keeps its rate when the list names the offices with wrong numbers', async () => {
  // Ohio's line leaves out other columns than Lorain County's, and Illinois' names fewer counts than its counties'.
  const store = await getCoreStore();
  for (const abbr of ['OH', 'IL']) assert.ok(computeStateMetric(store, abbr, 2024, 'mail_rejection_rate').value !== null, abbr);
  assert.equal(unexplainedInState(2024, 'OH').size, 0);
  assert.ok(unexplainedInState(2024, 'UT').has('ballots'), 'nothing says which offices sent the wrong ballots');
});

test('A state whose rate rests on several unusual numbers says how many offices filed them', async () => {
  const sentences = (await getStateDetail('VT', 2024))!.measures.map((m) => m.plainSentence).join(' ');
  assert.match(sentences, /depends on unusual numbers from \d+ offices: [^.]*Georgia[^.]*\. Without them, /);
});

test('Explore never shows a held-back count', async () => {
  const rows = (await getExploreData({ level: 'county', state: 'AR', year: 2008, measure: 'purge_rate', pageSize: 1000 })).rows;
  assert.equal(rows.find((r) => r.id === '23013')?.registeredVoters ?? null, null);
  assert.ok(rows.some((r) => r.registeredVoters !== null));
});

test('No county count is left that is far from the elections on both sides', async () => {
  const store = await getCoreStore();
  const near = (list: Array<{ year: number; registTot: number | null }>, year: number, step: number) =>
    list.find((r) => r.year === year + step && r.registTot)?.registTot ?? list.find((r) => r.year === year + 2 * step && r.registTot)?.registTot;
  const off: string[] = [];
  for (const list of store.countyHistoryByFips.values()) {
    for (const r of list) {
      const [before, after] = [near(list, r.year, -2), near(list, r.year, 2)];
      if (!r.registTot || !before || !after || Math.max(before, after) / Math.min(before, after) > 1.35) continue;
      const ratio = Math.min(...[before, after].map((v) => Math.max(v / r.registTot!, r.registTot! / v)));
      if (ratio > 1.6) off.push(`${r.countyName}, ${r.stateAbbr} ${r.year}: ${before}, ${r.registTot}, ${after}`);
    }
  }
  assert.deepEqual(off, [], 'check these and add them to corrections.csv and the known-error list');
});

test('Ballot counts that cannot be right are left out, and the numbers next to them stay', async () => {
  const faulkner = await getCountyDetail('05045', 2008);
  assert.equal(faulkner?.turnoutTotal, null);
  assert.ok(faulkner!.registeredVoters);
  assert.equal((await getCountyDetail('01003', 2014))?.turnoutTotal, null);
  const alabama = await getStateDetail('AL', 2014);
  assert.equal(alabama?.kpis.turnoutTotal, null);
  assert.ok(alabama!.kpis.registeredVoters);
  assert.match(alabama!.heldBack!.note, /Alabama's total of ballots cast/);
});

test('A place with two errors in one year leaves out both numbers', async () => {
  const county = await getCountyDetail('50001', 2008);
  assert.equal(county?.registeredVoters, null);
  assert.equal(county!.turnoutTotal, null);
  assert.match(county!.heldBack!.note, /registered voters.*ballots cast/);
});

test('No county ballot count is left that is far from the same kind of election on both sides', async () => {
  const store = await getCoreStore();
  const off: string[] = [];
  for (const list of store.countyHistoryByFips.values()) {
    const ballots = new Map(list.map((r) => [r.year, r.turnoutTot]));
    for (const r of list) {
      const [before, after] = [ballots.get(r.year - 4), ballots.get(r.year + 4)];
      if (!r.turnoutTot || !before || !after || Math.max(before, after, r.turnoutTot) < 1000) continue;
      const ratio = Math.min(...[before, after].map((v) => Math.max(v / r.turnoutTot!, r.turnoutTot! / v)));
      if (ratio > 3) off.push(`${r.countyName}, ${r.stateAbbr} ${r.year}: ${before}, ${r.turnoutTot}, ${after}`);
    }
  }
  assert.deepEqual(off, [], 'check these and add them to corrections.csv and the known-error list');
});

test('Old Town and Old Orchard Beach are in their own counties, and both county totals follow', async () => {
  for (const [id, name, fips, registered, ballots, mailBack, removedShare] of [
    ['2301955225', 'Old Town', '23019', 131_212, 88_276, 21_234, 17_697 / 131_212],
    ['2303155085', 'Old Orchard Beach', '23031', 192_731, 134_563, 42_767, 17_821 / 192_731],
  ] as const) {
    const town = await getTownDetail(id, 2024);
    assert.equal(town?.name, name);
    assert.equal(town!.county?.fips, fips);
    const county = await getCountyDetail(fips, 2024);
    assert.equal(county?.registeredVoters, registered);
    assert.equal(county!.turnoutTotal, ballots);
    assert.equal(county!.measures.find((m) => m.key === 'mail_rejection_rate')?.denominator, mailBack);
    assert.ok(Math.abs(county!.measures.find((m) => m.key === 'purge_rate')!.value! - removedShare) < 1e-9);
    const towns = county!.constituentVcus!;
    assert.ok(towns.some((v) => v.canonicalGeoId === id));
    assert.equal(towns.reduce((sum, v) => sum + (v.registeredVoters ?? 0), 0), registered);
  }
});

test('District pages leave out rates built on a county count that the site leaves out', async () => {
  const ny3 = await getDistrictDetail('NY', '3', 2016);
  const turnout = ny3!.measures.find((m) => m.key === 'turnout_of_registered')!;
  assert.equal(turnout.value, null);
  assert.equal(turnout.statusLabel, 'Inconsistent');
  assert.match(turnout.plainSentence, /Nassau County.*in 2016/);
  const later = await getDistrictDetail('NY', '3', 2022);
  assert.notEqual(later!.measures.find((m) => m.key === 'turnout_of_registered')!.statusLabel, 'Inconsistent');
});

test('A district whose counties left ballots blank does not show 0% turnout', async () => {
  const md2 = await getDistrictDetail('MD', '2', 2006);
  assert.ok(md2!.availableYears.includes(2006), 'it still has another number for 2006');
  const turnout = md2!.measures.find((m) => m.key === 'turnout_of_registered')!;
  assert.equal(turnout.value, null);
  assert.equal(turnout.statusLabel, 'No number');
});

test('Leaving out rejected mail ballots keeps the other mail numbers', async () => {
  const pima = await getCountyDetail('04019', 2024);
  const value = (key: string) => pima!.measures.find((m) => m.key === key)?.value ?? null;
  assert.equal(value('mail_rejection_rate'), null);
  assert.ok(value('mail_return_rate'));
  assert.match(pima!.heldBack!.note, /show its counts of .*rejected mail ballots, marked/);
});

test("The state's own count takes the place of a wrong one, and the note says so", async () => {
  const la = await getCountyDetail('06037', 2022);
  assert.equal(la!.measures.find((m) => m.key === 'mail_rejection_rate')?.numerator, 26_328);
  assert.match(la!.heldBack!.note, /use the state's own count of rejected mail ballots/);
  assert.equal((await getCountyDetail('18001', 2018))?.turnoutTotal, 11_333);
  const indiana = await getStateDetail('IN', 2018);
  assert.equal(indiana?.kpis.turnoutTotal, 2_308_258);
  assert.match(indiana!.heldBack!.note, /use the state's own count of ballots cast/);
});

test('A turnout rate that is only the wrong survey total again is left out', async () => {
  const store = await getCoreStore();
  assert.equal(computeStateMetric(store, 'MO', 2022, 'turnout_rate').value, null);
  assert.ok(computeStateMetric(store, 'MO', 2018, 'turnout_rate').value, 'the outside count differs from the survey');
});

test('That holds whether or not the published table still has the wrong total', async () => {
  const store = await getCoreStore();
  const withTotal = (key: string, total: number | null) =>
    ({ ...store, mart1ByStateYear: new Map(store.mart1ByStateYear).set(key, { ...store.mart1ByStateYear.get(key)!, eavs_turnout_tot: total }) });
  assert.equal(computeStateMetric(withTotal('2022:MO', null), 'MO', 2022, 'turnout_rate').value, null);
  assert.equal(computeStateMetric(withTotal('2012:MO', null), 'MO', 2012, 'turnout_rate').value, null);
  assert.ok(computeStateMetric(withTotal('2024:AZ', null), 'AZ', 2024, 'turnout_rate').value);
  assert.ok(computeStateMetric(withTotal('2018:IN', 2_308_258), 'IN', 2018, 'turnout_rate').value, "the state's own count is right");
});

test('A state rate needs enough voters behind it, counting the counties whose ballots are left out', async () => {
  const store = await getCoreStore();
  const metric = computeStateMetric(store, 'MO', 2022, 'provisional_rejection_per_1k');
  assert.equal(metric.value, null);
  assert.ok(metric.coverage < 0.8);
});

test('A city without a survey code still loses the numbers that are its whole county\'s', async () => {
  const offices = (await getCoreStore()).officesByStateYear.get('2016:IL')!;
  const [county, city] = offices.filter((o) => o.countyFips === '17143').sort((a, b) => b.code.length - a.code.length);
  assert.ok(city!.held.has('registered') && city!.held.has('ballots') && !city!.held.has('removed'));
  assert.ok(county!.held.has('removed'));
});

test('A district rate that its county totals contradict is not shown', async () => {
  const wv1 = await getDistrictDetail('WV', '1', 2016);
  assert.equal(wv1!.measures.find((m) => m.key === 'mail_rejection_rate')!.value, null);
});

test('A missing number of voters per poll worker says why', async () => {
  const label = async (fips: string, year: number) => (await getCountyDetail(fips, year))!.measures.find((m) => m.key === 'voters_per_pollworker')!.statusLabel;
  assert.equal(await label('48001', 2012), 'Inconsistent');
  // Navajo County, Arizona, filed 0 early voters, and Randolph County, Illinois, counted its mail voters among them.
  for (const [fips, filed] of [['04017', '0'], ['17157', '3,739']]) {
    assert.equal(await label(fips!, 2024), 'Inconsistent', fips);
    const early = (await getCountyDetail(fips!, 2024))!.inconsistent!.numbers.find((n) => n.label === 'People who voted early in person');
    assert.equal(early?.filed, filed, fips);
  }
});

test('A county or town without voters per poll worker gets a reason that fits what it filed', async () => {
  const store = await getCoreStore();
  // Narrow strictly to (surveyRow, question) pairs present in live R2 that are absent from local corrections.csv.
  const localByRow = new Map<string, string[]>();
  for (const row of loadCorrections()) {
    if (row.level !== 'row' || !row.columns) continue;
    const surveyRow = `${row.Year}|${row.State_Abbr}|${row.FIPSCode || 'NA'}|${row.Jurisdiction_Name ?? ''}`;
    const existing = localByRow.get(surveyRow) ?? [];
    for (const pattern of row.columns.split(';')) {
      const trimmed = pattern.trim();
      if (trimmed) existing.push(trimmed);
    }
    localByRow.set(surveyRow, existing);
  }
  const matchesLocal = (surveyRow: string, question: string): boolean =>
    (localByRow.get(surveyRow) ?? []).some((p) =>
      p === question || (p.endsWith('*') && question.startsWith(p.slice(0, -1))),
    );
  const released = await loadOptionalParquetTable('survey-inconsistent-numbers', ['eavs_row_id', 'question'], {
    questions: ['turnout_tot', 'turnout_ed', 'turnout_ev', 'pworker_tot'],
  });
  const stillLeftOut = new Set(
    released
      .map((r) => [officeRow(r), String(r.question)] as const)
      // The local list names an office without the number that ends its row's id.
      .filter(([surveyRow, question]) => !matchesLocal(surveyRow.replace(/\|\d+$/, ''), question))
      .map(([surveyRow]) => surveyRow),
  );
  const seen: Partial<Record<Missing, number>> = {};
  for (const c of store.countyYearMap.values()) {
    const { missing } = getMetricFromCounty(c, 'voters_per_pollworker');
    if (!missing) continue;
    seen[missing] = (seen[missing] ?? 0) + 1;
    const offices = (store.officesByStateYear.get(`${c.year}:${c.stateAbbr}`) ?? []).filter((o) => o.countyFips === c.fips);
    const where = `${c.year} ${c.fips}`;
    if (missing === 'not_reported') assert.ok(!offices.some((o) => o.pollWorkers), `${where} did file poll workers`);
    if (missing === 'incomplete') assert.ok(offices.some((o) => o.electionDay == null || o.earlyVoting == null || !o.pollWorkers || stillLeftOut.has(o.surveyRow)), `${where} left nothing out`);
  }
  for (const [town, office] of store.officeOfTown) {
    if (getMetricFromVcu(town, 'voters_per_pollworker').missing === 'not_reported') assert.ok(!office.pollWorkers, `${town.year} ${town.canonicalGeoId} did file poll workers`);
  }
  assert.ok(seen.not_reported! > 1000 && seen.incomplete! > 1000 && seen.inconsistent! > 1000, JSON.stringify(seen));
});

test('A state with more ballots than registered voters says how that can happen', async () => {
  assert.match((await getStateDetail('WY', 2012))!.summarySentence, /more ballots than registered voters/);
  assert.doesNotMatch((await getStateDetail('WY', 2024))!.summarySentence, /more ballots than registered voters/);
});

test('Every note about left-out numbers names them', async () => {
  const store = await getCoreStore();
  const counties = [...store.countyYearMap.values()].flatMap((c) => (c.heldBack ? [[`${c.year} ${c.fips}`, c.heldBack.note]] : []));
  const towns = [...store.vcuByStateYear].flatMap(([key, rows]) => rows.flatMap((v) => (v.heldBack ? [[`${key} ${v.canonicalGeoId}`, v.heldBack.note]] : [])));
  assert.ok(counties.length > 300 && towns.length > 300);
  for (const [where, note] of [...counties, ...towns]) assert.doesNotMatch(note!, /(count|counts|of) ?[.,]|undefined|  /, where);
});

test("New Hampshire's cities count in their counties in 2004", async () => {
  const hillsborough = await getCountyDetail('33011', 2004);
  assert.ok(hillsborough!.registeredVoters! > 240_000, 'with Manchester and Nashua');
});

test('A page shows an inconsistent number as filed, marked, next to what it conflicts with', async () => {
  const ellis = (await getCountyDetail('20051', 2004))!;
  assert.equal(ellis.turnoutTotal, null, 'nothing is worked out from it');
  assert.deepEqual(splitMark(ellis.shown.ballots!), { text: '14,029', marked: true });
  const ballots = ellis.inconsistent!.numbers.find((n) => n.label === 'Ballots cast')!;
  assert.equal(ballots.filed, '14,029');
  assert.ok(ballots.others.some((o) => o.label === 'In 2008'));
  assert.ok(ellis.inconsistent!.reasons.some((r) => /12,187 votes/.test(r)));
  assert.ok(ellis.inconsistent!.reasons.every((r) => !/Phillips/.test(r)), 'only this county');
  const turnout = (await getCountyDetail('20051', 2008))!.history.find((h) => h.year === 2004)!;
  assert.ok(splitMark(turnout.shown.ballots!).marked, 'the table of past elections shows it too');
});

test('A state shows the total of the federal file next to an outside count', async () => {
  const alabama = (await getStateDetail('AL', 2014))!;
  assert.equal(alabama.kpis.shown.ballots, '2,986,782 (inconsistent)');
  assert.ok(alabama.inconsistent!.numbers[0]!.others.some((o) => o.label === "UF Election Lab's count" && o.value === '1,191,274'));
});

test('Every inconsistent count is shown, unless the federal file has none', async () => {
  const store = await getCoreStore();
  const places = [...store.countyYearMap.values(), ...store.vcuRows].flatMap((p) => p.heldBack ?? []);
  let shown = 0;
  for (const p of places) {
    assert.ok(p.filed, p.erratumIds.join());
    shown += Object.keys(p.filed).length;
    for (const count of Object.keys(p.filed) as Array<keyof typeof COUNT_WORDS>) assert.ok(p.note.includes(COUNT_WORDS[count]), `${p.note} doesn't name ${count}`);
    if (!Object.keys(p.filed).length) assert.match(p.note, /The file has no usable number|use the state's own count/);
    assert.doesNotMatch(p.note, /[Ll]eft out|undefined/);
  }
  assert.ok(shown > 2000, String(shown));
});

test('A rate that cannot be worked out names the numbers behind it', async () => {
  const pima = (await getCountyDetail('04019', 2024))!.measures.find((m) => m.key === 'mail_rejection_rate')!;
  assert.equal(pima.statusLabel, INCONSISTENT);
  assert.match(pima.plainSentence, /has [\d,]+ for .*rejected mail ballots/);
});

test('The evidence for many places is cut down to the place on the page', () => {
  const text = 'Too many ballots, vs. the votes: Ash County (2012|TX|4800100000: 5 vs 4 votes); St. Elm County (2012|TX|4800300000: 9 (all) vs 7 votes). The state adds up to 14.';
  assert.equal(
    evidenceFor(text, 2012, 'TX', [{ office: '4800300000', name: 'ST. ELM COUNTY' }]),
    'Too many ballots, vs. the votes: St. Elm County (2012|TX|4800300000: 9 (all) vs 7 votes). The state adds up to 14.',
  );
  assert.equal(evidenceFor(text, 2012, 'TX', []), 'Too many ballots, vs. the votes. The state adds up to 14.');
  assert.equal(evidenceFor('One place (5 vs 4).', 2012, 'TX', []), 'One place (5 vs 4).');
});

test('A page shows the numbers we changed, as the federal file has them, with the reason', async () => {
  // Peru's 1,286 voters are on Norway's row in the 2012 file, and Peru's row has 230.
  const peru = (await getTownDetail('2301758270', 2012))!.changed!;
  const voters = peru.numbers.find((n) => n.label === 'Registered voters')!;
  assert.equal(voters.filed, '230');
  assert.deepEqual(voters.others, [{ label: 'What we use', value: '1,286' }]);
  assert.ok(peru.reasons.some((r) => /^Registered voters: .*on the row of Norway/.test(r)));

  const oxford = (await getCountyDetail('23017', 2012))!;
  const total = oxford.changed!.numbers.find((n) => n.label === 'Registered voters')!;
  assert.equal(total.others[0]!.value, oxford.shown.registered);
  assert.ok(oxford.changed!.places.some((p) => p.name === 'Peru' && p.path.endsWith('/2301758270')));

  assert.equal((await getTownDetail('2301758270', 2016))!.changed, null, 'nothing changed there that year');
});

test('Every changed number belongs to an office that the site knows', async () => {
  const store = await getCoreStore();
  const offices = [...store.officesByStateYear.values()].flat();
  const rows = new Set(offices.map((o) => o.surveyRow));
  assert.equal(rows.size, offices.length, 'two offices share a row');
  let changed = 0;
  for (const year of store.availableYears) {
    for (const row of (await loadChanges(year)).keys()) {
      assert.ok(rows.has(row), row);
      changed += 1;
    }
  }
  assert.ok(changed > 1000, `${changed} rows`);
});

test('A number that was moved and then read as no answer shows both reasons', () => {
  const row = { eavs_row_id: '2012|ME|2301758270|PERU|1', question: 'remov_tot' };
  const moved = [{ ...row, filed_number: 12, number: 0, reason: 'other_row', evidence: 'It sat on another row.' }];
  const unanswered = [{ ...row, filed_number: 0, reason: 'other_numbers', evidence: 'The 0 stands for no answer.' }];
  assert.deepEqual(mergeChanges(moved, unanswered).get(row.eavs_row_id)?.get('removed'), {
    filed: 12,
    moved: 0,
    number: null,
    reasons: ['other_row', 'other_numbers'],
    evidence: 'It sat on another row. The 0 stands for no answer.',
    tables: ['survey-changed-values', 'survey-unanswered-numbers'],
  });
  assert.deepEqual(unansweredCounts(unanswered).get(row.eavs_row_id), ['removed']);
  // The file has nothing there, and neither do we.
  assert.equal(mergeChanges([{ ...moved[0]!, filed_number: null }], unanswered).size, 0);
});

test('A number that we changed and that is still inconsistent stands in one box, as the file has it', async () => {
  const addison = (await getCountyDetail('50001', 2016))!;
  const workers = addison.inconsistent!.numbers.find((n) => n.label === 'Poll workers')!;
  assert.equal(workers.filed, '8');
  assert.deepEqual(workers.others[0], { label: 'After our change', value: '11' });
  assert.match(addison.inconsistent!.note, /We changed numbers of .* in Addison/);
  assert.ok(!addison.changed?.numbers.some((n) => n.label === 'Poll workers'));
});

test('A total that uses the state\'s own count says so, and names the places', async () => {
  const jersey = (await getStateDetail('NJ', 2012))!;
  const ballots = jersey.changed!.numbers.find((n) => n.label === 'Ballots cast')!;
  assert.notEqual(ballots.filed, jersey.kpis.shown.ballots);
  assert.equal(ballots.others[0]!.value, jersey.kpis.shown.ballots);
  assert.match(jersey.changed!.note, /use the state's own count for 21 offices in New Jersey/);
  assert.equal(jersey.changed!.places.length, 21);
  assert.deepEqual(jersey.changed!.tables, ['survey-inconsistent-numbers']);
});

test('A state with its own total shows no total in between, and names every place with a count of its own', async () => {
  const utah = (await getStateDetail('UT', 2016))!.inconsistent!;
  const ballots = utah.numbers.find((n) => n.label === 'Ballots cast')!;
  assert.equal(ballots.others[0]!.label, "The state's own count");
  assert.ok(!ballots.others.some((o) => o.label === 'After our change'));
  for (const name of ['Cache County', 'Iron County', 'Utah County', 'Washington County']) assert.ok(utah.towns!.some((t) => t.name === name), name);
});

test('Offices that only traded numbers are no reason for a changed total, even if one of them has a count of its own', async () => {
  const vermont = await getStateDetail('VT', 2020);
  const box = [vermont!.inconsistent, vermont!.changed].find((b) => b?.numbers.some((n) => n.label === 'Ballots cast'))!;
  assert.match(box.note, /We use the state's own count for 4 offices in Vermont, which changes this total\./);
  assert.doesNotMatch(box.note, /We changed numbers/);
});

test('A town with the state\'s own count of ballots gets its rates from it', async () => {
  const store = await getCoreStore();
  const town = store.vcuByStateYear.get('2022:VT')!.find((t) => t.heldBack?.official?.ballots && t.registeredVoters)!;
  assert.equal(town.turnoutTotal, town.heldBack!.official!.ballots);
  const line = (await getTownDetail(town.canonicalGeoId, 2022))!.measures.find((m) => m.key === 'provisional_rejection_per_1k')!;
  assert.notEqual(line.statusLabel, INCONSISTENT);
});

test('A total leaves out numbers that we read as no answer, also where they are inconsistent', async () => {
  // In Connecticut, the poll workers of nearly every town were worked out and not counted.
  for (const year of [2020, 2022, 2024]) {
    const connecticut = (await getStateDetail('CT', year))!;
    const workers = connecticut.changed!.numbers.find((n) => n.label === 'Poll workers')!;
    assert.deepEqual(workers.others, [{ label: 'What we use', value: 'No number' }], String(year));
  }
});

test('A page tells an error in numbers that it uses, even where it has nothing to mark', async () => {
  const errors = async (fips: string, year: number) => (await getCountyDetail(fips, year))!.errata.map((e) => e.issue);
  assert.ok((await errors('01001', 2024)).some((text) => /67 Alabama counties/.test(text)));
  // Overseas and military ballots have no mark on the page. The error names only some counties.
  const [inList, outside] = [await errors('05119', 2020), await errors('05001', 2020)];
  assert.ok(inList.some((text) => /provisional/i.test(text)), inList.join());
  assert.deepEqual(outside.filter((text) => /provisional/i.test(text)), []);
});

test('An unusual number that nothing contradicts is told and still used', async () => {
  const store = await getCoreStore();
  let told = 0;
  for (const year of store.availableYears) {
    const all = await loadUnusual(year);
    const offices = [...store.officesByStateYear].filter(([key]) => key.startsWith(`${year}:`)).flatMap(([, list]) => list);
    for (const office of offices) {
      for (const u of ofOffice(all, office)) {
        if (u.count === null) assert.ok(u.question && u.why, 'a separately reviewed question needs its explanation');
        else assert.ok(!office.held.has(kindOf(u.count)), `${office.surveyRow} ${u.count} has both marks`);
        assert.ok(u.why || u.number > 2 * u.others!.highest || 2 * u.number < u.others!.lowest, office.surveyRow);
        told += 1;
      }
    }
  }
  // The list is empty until the first release that has it.
  if (store.catalog.datasets.some((d) => d.alias === 'survey-unusual-numbers')) assert.ok(told > 300, `${told} numbers`);
});

test('In a box with a range for one number, a number without one points to its reason', () => {
  const ranged = { count: 'mailSent' as const, number: 79, others: { lowest: 793, highest: 7025, surveys: 9 }, isAgainstSurveys: true, why: null };
  const read = { count: 'mailReturned' as const, number: 19, others: null, isAgainstSurveys: false, why: 'The office reported 19.' };
  assert.match(describe([ranged, read], 'Pettis County')!.numbers[1]!.others[0]!.value, /What we could compare/);
  assert.deepEqual(describe([read], 'Pettis County')!.numbers[0]!.others, []);
});

test('A box says that a number looks odd next to other surveys only if it was compared with those', () => {
  const zero = { count: 'mailRejected' as const, number: 0, others: null, isAgainstSurveys: true, why: 'The office gave 0, but 38 in 2020 and 318 in 2022.' };
  const other = { ...zero, isAgainstSurveys: false, why: 'The office gave 0. Offices with about as many voters hardly ever did.' };
  assert.match(describe([zero], 'Mobile County')!.note, /It looks odd next to other surveys/);
  assert.match(describe([other], 'Mobile County')!.note, /It looks odd next to what we compared it with/);
  assert.match(describe([zero, other], 'Mobile County')!.note, /They look odd next to what we compared them with/);
});

test('Each box names the file behind its numbers, with an address and the office\'s row', async () => {
  const ellis = (await getCountyDetail('20051', 2004))!.inconsistent!;
  assert.match(ellis.files[0]!.url!, /^https:.*EAVS_Time_Series/);
  assert.deepEqual(ellis.files[0]!.rows, ['2004, KS, 2005100000, ELLIS COUNTY']);
  assert.ok(ellis.files.some((f) => /votes for president/.test(f.name) && f.url));
  assert.match(ellis.answers!, /registered voters 17,895/);
  const suffolk = (await getCountyDetail('36103', 2018))!.unusual!;
  assert.ok(suffolk.files.length && suffolk.numbers.every((n) => n.years!.length >= 5));
});

test('A state\'s inconsistent totals come with a reason and a file', async () => {
  const state = (await getStateDetail('MO', 2022))!.inconsistent!;
  assert.ok(state.reasons.length && state.files.length);
  assert.ok(state.towns!.some((p) => p.path === '/places/mo/29001'));
});

test('A source that the list of errors names keeps its name and address, and our own files are left out', () => {
  assert.deepEqual(filesNamed('EAVS_Time_Series_2004_2024.xlsx (v2.0); Vermont Secretary of State, Turnout, https://example.org/a%20b(2).pdf; answers/assets/corrections.csv'), [
    { name: 'Vermont Secretary of State, Turnout', url: 'https://example.org/a%20b(2).pdf', copy: null, rows: [] },
  ]);
  assert.equal(filesNamed('Missouri official results, by county as listed at https://en.wikipedia.org/wiki/X')[0]!.name, 'Missouri official results, by county, as listed on en.wikipedia.org');
  assert.equal(filesNamed('votes for governor by county, https://en.wikipedia.org/wiki/Y')[0]!.name, 'votes for governor by county, as listed on en.wikipedia.org');
});

test('A list of errors leaves out a long list of places, and says where their numbers are', () => {
  const places = Array.from({ length: 40 }, (_, i) => `Place ${String.fromCharCode(65 + (i % 26))} County (1,${100 + i} ballots, 900 votes)`).join('; ');
  assert.equal(evidenceInBrief(`Too many ballots. ${places}.`), "Too many ballots. The table of inconsistent numbers names each place, with its numbers.");
  assert.equal(evidenceInBrief('Too many ballots. Ellis County (14,029 ballots).'), 'Too many ballots. Ellis County (14,029 ballots).');
});

test('A summary never rests on an unusual number, and the measure says so', async () => {
  const measure = (key: string, status: 'higher' | 'typical') => ({ key, status, value: 1, label: key, plainSentence: 'High.' }) as unknown as StateMeasureCompare;
  const unusual = { note: '', counts: ['mailRejected'], numbers: [], reasons: [], places: [], files: [] };
  const { measures, doubtful, stoodOut } = tellUnusual([measure('mail_rejection_rate', 'higher'), measure('purge_rate', 'higher')], unusual);
  assert.deepEqual([...doubtful], ['mail_rejection_rate']);
  assert.deepEqual([...stoodOut], ['mail_rejection_rate']);
  assert.equal(measures[0]!.status, 'no_comparison');
  assert.equal(measures[0]!.statusLabel, 'Unusual, not proven wrong');
  assert.equal(measures[0]!.plainSentence, 'High. Based on an unusual reported count. We show this rate so you can examine it. We did not use it to select a finding. See why.');
  assert.equal(measures[1]!.plainSentence, 'High.');
  assert.equal(
    notInSummary(measures, stoodOut),
    "We also show the rate of rejected mail ballots below. We don't call it higher or lower than most, or pick a finding by it, because a number behind it is unusual, not proven wrong.",
  );
  assert.equal(notInSummary([measure('mail_rejection_rate', 'typical')], new Set()), '');
  // Ratio measures never take "the rate of".
  const ratio = (key: string, label: string) => ({ ...measure(key, 'higher'), label }) as unknown as StateMeasureCompare;
  assert.equal(
    notInSummary([ratio('voters_per_pollworker', 'Voters per poll worker')], new Set(['voters_per_pollworker'])),
    "We also show voters per poll worker below. We don't call it higher or lower than most, or pick a finding by it, because a number behind it is unusual, not proven wrong.",
  );
  assert.equal(
    notInSummary([ratio('voters_per_polling_place', 'Voters per polling place')], new Set(['voters_per_polling_place'])),
    "We also show voters per polling place below. We don't call it higher or lower than most, or pick a finding by it, because a number behind it is unusual, not proven wrong.",
  );
  assert.equal(
    notInSummary(
      [measure('mail_rejection_rate', 'higher'), ratio('voters_per_pollworker', 'Voters per poll worker')],
      new Set(['mail_rejection_rate', 'voters_per_pollworker']),
    ),
    "We also show the rate of rejected mail ballots and voters per poll worker below. We don't call them higher or lower than most, or pick a finding by them, because a number behind them is unusual, not proven wrong.",
  );
});

test("A state's page explains every rate that it calls inconsistent", async () => {
  const store = await getCoreStore();
  let explained = 0;
  for (const year of store.availableYears) {
    for (const abbr of store.statesByAbbr.keys()) {
      const state = (await getStateDetail(abbr, year))!;
      assert.doesNotMatch(JSON.stringify([state.unusual, state.errata]), /[^.]\.\.(?!\.)/, `${abbr} ${year} has two periods in a row`);
      if (!state.measures.some((m) => m.statusLabel === INCONSISTENT)) continue;
      const box = state.inconsistent;
      assert.ok(box?.reasons.length && box.files.length, `${abbr} ${year} has no reason or file`);
      assert.ok(box.numbers.length || /The file has no usable/.test(box.note), `${abbr} ${year} has no number`);
      explained += 1;
    }
  }
  assert.ok(explained > 50, String(explained));
  // No county's page shows ballots from abroad, so the state's page gives the figures and doesn't send readers there for them.
  const mexico = (await getStateDetail('NM', 2020))!.inconsistent!;
  assert.ok(mexico.reasons.some((r) => /6,292 of 6,292/.test(r)));
  assert.ok(mexico.towns!.length < 10);
  // One small county's mistake isn't why Michigan has no number of voters per poll worker.
  assert.equal((await getStateDetail('MI', 2020))!.inconsistent!.reasons.length, 1);
  // Nor are the poll workers of one county and the Election Day voters of two why Indiana has none. Its ballots are.
  for (const [abbr, year, numbers] of [['IN', 2018, ['Ballots cast', 'Mail ballots sent out', 'Mail ballots sent back']], ['NC', 2016, ['Ballots cast']]] as const) {
    const box = (await getStateDetail(abbr, year))!.inconsistent!;
    assert.deepEqual(box.numbers.map((n) => n.label), numbers, `${abbr} ${year}`);
    assert.match(box.note, /state's own count of ballots cast, but not of the people who voted in person/);
  }
});

test("A page doesn't mark ballots that the state's own count stands in for, and says why that count isn't enough", () => {
  const note = (year: number, abbr: string, name: string, ...kinds: HeldCount[]) =>
    withRatesOfState(null, year, abbr, name, new Set(kinds), (list) => Object.fromEntries(list.map((kind) => [kind, 4_690_195])), () => 0.5)!.note;
  const [marked, own] = [/We show what the file adds up to, marked “inconsistent”\./, /but not of the people who voted in person, so we don't work out voters per poll worker\.$/];
  // The state's count replaces the ballots of every county that North Carolina's errors of 2016 name.
  assert.match(note(2016, 'NC', 'North Carolina', 'ballots'), own);
  assert.doesNotMatch(note(2016, 'NC', 'North Carolina', 'ballots'), marked);
  // Nothing replaces New Jersey's Election Day voters of 2020.
  assert.match(note(2020, 'NJ', 'New Jersey', 'election_day'), marked);
  assert.doesNotMatch(note(2020, 'NJ', 'New Jersey', 'election_day'), own);
});

test('Where every office sent a wrong total, no rate is said to leave some of them out', () => {
  const note = (everywhere: Set<'ballots'>) =>
    heldBackForState(2006, 'IN', 'Indiana', new Set(), everywhere, () => ({ ballots: 1_549_749 }))!.note;
  assert.match(note(new Set(['ballots'])), /Every office's number of ballots cast is wrong, so we don't work out any rate from them\.$/);
  assert.match(note(new Set()), /leave out the offices with missing or wrong numbers\.$/);
});

test('heldInCounty and heldInState match split county_total/state_total rows and intra-county swaps do not flag exclusions', () => {
  // Intra-county trade (2024 VT Essex 5000724175 inside 50007): held on the town, not excluded from the county total.
  const essexOffice = heldBackForOffice(2024, 'VT', '5000724175', '50007');
  assert.ok(essexOffice.held.size > 0);
  assert.equal(essexOffice.heldInCounty.size, 0);
  const essexTown = { year: 2024, stateAbbr: 'VT', countyFips: '50007', heldBack: heldBackForTown(2024, 'VT', '5000724175', 'Essex') };
  assert.equal(hasExcludedLocalAnswers([essexOffice], [essexTown]), false);

  // Cross-county trades whose county_total row has reordered, subset, or expanded columns still hold in county.
  const cases: Array<[number, string, string, string, HeldCount[]]> = [
    [2022, 'CT', '0901586790', '09180', ['registered', 'active']],
    // The other town of that trade. It moves its large county's total by half a percent, so no line marks the total.
    [2022, 'CT', '0900387070', '09110', ['registered', 'active']],
    [2020, 'CT', '0900532290', '09160', ['polling_places']],
    [2008, 'VT', '5000153950', '50001', ['removed_not_voting']],
  ];
  for (const [year, abbr, code, county, expected] of cases) {
    const res = heldBackForOffice(year, abbr, code, county);
    for (const c of expected) assert.ok(res.heldInCounty.has(c), `${year} ${abbr} ${code} missing ${c} in heldInCounty`);
    assert.equal(hasExcludedLocalAnswers([res], []), true, `${year} ${abbr} ${code} should report local exclusion`);
  }
  // VT 2008 Addison County (50001) also carries county_total remov_tot from VT_2008_REMOVALS_ABOVE_VOTERS,
  // matching answers/tables/jurisdictions.sql's wrong_counties join.
  assert.equal(heldBackForOffice(2008, 'VT', '5000153950', '50001').heldInCounty.has('removed'), true);
  assert.equal(heldBackForOffice(2020, 'CT', '0900532290', '09160').heldInCounty.has('registered'), false);

  // Without townCounty, heldInCounty stays conservative (matches held).
  const conservative = heldBackForOffice(2024, 'VT', '5000724175');
  assert.deepEqual([...conservative.heldInCounty].sort(), [...conservative.held].sort());

  // cause === 'size' always remains in heldInCounty.
  assert.ok(heldBackForOffice(2024, 'CT', '0900174190', '09120').heldInCounty.has('registered'));

  // Split state_total row (MS 2014 Issaquena): early_voting stays in heldInState.
  assert.ok(heldBackForOffice(2014, 'MS', '2805500000', '28055').heldInState.has('early_voting'));
});

test('a row that repeats other numbers says whose they are, and never counts in a rate', () => {
  // Rock Island filed its voters of 2016 again. Hancock has Gilmer's removals, so those are in the file twice.
  assert.match(heldBackForCounty(2018, 'IL', '17161', 'Rock Island County')!.note, /^The federal survey file for 2018 repeats numbers that Rock Island County gave in an earlier survey\. /);
  assert.match(heldBackForCounty(2020, 'WV', '54029', 'Hancock County')!.note, /^The federal survey file for 2020 gives Hancock County the same numbers as another county\. /);
  assert.ok(heldBackForOffice(2018, 'IL', '1716100000', '17161').heldInState.has('registered'));
  assert.ok(heldBackForOffice(2020, 'WV', '5402900000', '54029').heldInState.has('removed'));
  // Two towns that have each other's ballots still add up to the state's.
  assert.equal(heldBackForOffice(2020, 'RI', '4400977000', '44009').heldInState.has('ballots'), false);
});

test('literal NA FIPSCode falls back to jurisdiction name without colliding across offices', () => {
  for (const missing of ['', '   ', 'NA', ' na ', null, undefined]) {
    assert.equal(officeCode(missing, 'BROWN COUNTY'), 'BROWN COUNTY');
  }
  assert.equal(officeCode('5500900000', 'BROWN COUNTY'), '5500900000');

  // All 18 NA-FIPS rows in answers/assets/corrections.csv must key by jurisdiction name, never 'NA'.
  // WI_2008_SOURCES_DO_NOT_FIT_ALL_FORMS splits across multiple rules because columns differ per county.
  const wiOffices = HELD_BACK.filter((r) => r.erratumId === 'WI_2008_SOURCES_DO_NOT_FIT_ALL_FORMS').flatMap((r) => r.offices);
  assert.ok(wiOffices.includes('BROWN COUNTY') && wiOffices.includes('DANE COUNTY'));
  for (const rule of HELD_BACK) {
    assert.equal(rule.offices.some((o) => o.trim().toUpperCase() === 'NA'), false, `${rule.erratumId} collided on NA`);
  }
  assert.equal(heldBackForOffice(2008, 'WI', 'NA').held.size, 0);

  // readOffices preserves surveyRow YYYY|ST|NA|NAME while isolating code and sameOffice size history.
  const rows = [
    { eavs_row_id: '2008|WI|NA|BROWN COUNTY', Year: 2008, State_Abbr: 'WI', FIPSCode: 'NA', Jurisdiction_Name: 'BROWN COUNTY', county_fips: '55009', regist_tot: 150_000 },
    { eavs_row_id: '2008|WI|NA|DANE COUNTY', Year: 2008, State_Abbr: 'WI', FIPSCode: 'NA', Jurisdiction_Name: 'DANE COUNTY', county_fips: '55025', regist_tot: 300_000 },
    { eavs_row_id: '2010|WI|NA|BROWN COUNTY', Year: 2010, State_Abbr: 'WI', FIPSCode: 'NA', Jurisdiction_Name: 'BROWN COUNTY', county_fips: '55009', regist_tot: null },
    { eavs_row_id: '2010|WI|NA|DANE COUNTY', Year: 2010, State_Abbr: 'WI', FIPSCode: 'NA', Jurisdiction_Name: 'DANE COUNTY', county_fips: '55025', regist_tot: 310_000 },
  ];
  const parsed = readOffices(rows, new Map(), []);
  assert.deepEqual(parsed.map((o) => o.surveyRow), rows.map((r) => r.eavs_row_id));
  assert.deepEqual(parsed.map((o) => o.code), ['55009', '55025', '55009', '55025']);
  const brown2010 = parsed.find((o) => o.surveyRow === '2010|WI|NA|BROWN COUNTY')!;
  const dane2010 = parsed.find((o) => o.surveyRow === '2010|WI|NA|DANE COUNTY')!;
  assert.equal(brown2010.size, 150_000, 'Brown 2010 inherits Brown 2008, never Dane');
  assert.equal(dane2010.size, 310_000);
});

test('LOCAL_SWAPS matches jurisdictions.sql across all corrections.csv errata and fails closed on planted edge cases', () => {
  // Exact 100% parity with answers/tables/jurisdictions.sql local_swaps on live answers/assets/corrections.csv.
  assert.deepEqual(
    [...LOCAL_SWAPS].sort(),
    [
      '2008:CT:CT_2008_WINDSOR_MACHINES_TRADED',
      '2020:CT:CT_2020_WINDSOR_MACHINES_TRADED',
      '2022:CT:CT_2022_WINDSOR_MACHINES_TRADED',
      '2022:VT:VT_2022_ESSEX_NUMBERS_ON_OTHER_ROW',
      '2024:CT:CT_2024_WINDSOR_MACHINES_TRADED',
      '2024:VT:VT_2024_ESSEX_NUMBERS_ON_OTHER_ROW',
    ],
  );

  // Split/cross-county/county-total errata must never be misclassified as intra-county swaps.
  for (const id of [
    'CT_2018_TOTALS_ADDED_UP_OVER_TWO_TOWNS',
    'CT_2022_VOTERS_TRADED',
    'CT_2020_GRANBY_AND_GOSHEN_TRADED',
  ]) {
    const matching = HELD_BACK.filter((r) => r.erratumId === id);
    assert.ok(matching.length > 0, `expected rules for ${id}`);
    for (const rule of matching) assert.equal(staysInOneCounty(rule), false, `${id} (${rule.places.join(',')})`);
  }

  // Real positive controls: VT 2022 & 2024 Essex intra-county swaps stay counted in Chittenden County (50007).
  // In 2022, only election_day stays in heldInCounty because VT_2022_BALLOTS_TOO_HIGH marks county_total 50007 turnout_ed.
  const essex2022Rule = HELD_BACK.find((r) => r.erratumId === 'VT_2022_ESSEX_NUMBERS_ON_OTHER_ROW')!;
  assert.equal(staysInOneCounty(essex2022Rule), true);
  const essex2022 = heldBackForOffice(2022, 'VT', '5000724175', '50007');
  assert.ok(essex2022.held.has('registered') && essex2022.held.has('ballots') && essex2022.held.has('election_day'));
  assert.deepEqual([...essex2022.heldInCounty], ['election_day']);
  const essex2024 = heldBackForOffice(2024, 'VT', '5000724175', '50007');
  assert.ok(essex2024.held.size > 0);
  assert.equal(essex2024.heldInCounty.size, 0);
  const essex2024Town = { year: 2024, stateAbbr: 'VT', countyFips: '50007', heldBack: heldBackForTown(2024, 'VT', '5000724175', 'Essex') };
  assert.equal(hasExcludedLocalAnswers([essex2024], [essex2024Town]), false);

  const row = (erratum_id: string, canonical_geo_id: string, overrides: Record<string, string> = {}) => ({
    erratum_id,
    Year: '2024',
    State_Abbr: 'CT',
    level: 'row',
    canonical_geo_id,
    cause: 'rows',
    action: 'blank',
    columns: 'turnout_tot',
    ...overrides,
  });

  // Planted negative controls + synthetic positive control.
  const swaps = localSwapsFromCorrections([
    // 1. Split multi-county erratum: 2 towns in 09003 on one column group + 1 town in 09015 on another.
    row('SPLIT_MULTI_COUNTY', '0900387000', { columns: 'turnout_tot;turnout_ed' }),
    row('SPLIT_MULTI_COUNTY', '0900387070', { columns: 'turnout_tot;turnout_ed' }),
    row('SPLIT_MULTI_COUNTY', '0901586790', { columns: 'turnout_tot' }),
    // 2. Split erratum with 2 towns in one county plus a county_total row on different columns.
    row('SPLIT_WITH_COUNTY_TOTAL', '0900387000', { columns: 'turnout_tot;turnout_ed' }),
    row('SPLIT_WITH_COUNTY_TOTAL', '0900387070', { columns: 'turnout_tot;turnout_ed' }),
    row('SPLIT_WITH_COUNTY_TOTAL', '09110', { level: 'county_total', columns: 'turnout_tot' }),
    // 3. Single-place cause='rows' rule (even across two column-group rows for the same town).
    row('SINGLE_PLACE', '0900387000', { columns: 'turnout_tot' }),
    row('SINGLE_PLACE', '0900387000', { columns: 'regist_tot' }),
    // 4. Non-10-digit municipal IDs that collide on .slice(0, 5) — including 10-char non-digit IDs!
    row('ME_NON_FIPS', 'ME_NAME_01', { State_Abbr: 'ME' }),
    row('ME_NON_FIPS', 'ME_NAME_02', { State_Abbr: 'ME' }),
    row('IL_NON_FIPS', 'IL_BOARD_1', { State_Abbr: 'IL' }),
    row('IL_NON_FIPS', 'IL_BOARD_2', { State_Abbr: 'IL' }),
    row('WI_NON_FIPS', 'WI_02350', { State_Abbr: 'WI' }),
    row('WI_NON_FIPS', 'WI_33475', { State_Abbr: 'WI' }),
    row('NA_AND_BLANK', 'NA', { State_Abbr: 'WI' }),
    row('NA_AND_BLANK', '', { State_Abbr: 'WI' }),
    // 5. Positive control: 2 distinct 10-digit towns in the same county (even split across column groups).
    row('VALID_INTRA_COUNTY', '5000724175', { State_Abbr: 'VT', columns: 'turnout_tot' }),
    row('VALID_INTRA_COUNTY', '5000724400', { State_Abbr: 'VT', columns: 'turnout_tot;regist_tot' }),
  ]);

  for (const [stateAbbr, erratumId] of [
    ['CT', 'SPLIT_MULTI_COUNTY'],
    ['CT', 'SPLIT_WITH_COUNTY_TOTAL'],
    ['CT', 'SINGLE_PLACE'],
    ['ME', 'ME_NON_FIPS'],
    ['IL', 'IL_NON_FIPS'],
    ['WI', 'WI_NON_FIPS'],
    ['WI', 'NA_AND_BLANK'],
  ] as const) {
    assert.equal(staysInOneCounty({ year: 2024, stateAbbr, erratumId, cause: 'rows' }, swaps), false, erratumId);
  }
  assert.equal(staysInOneCounty({ year: 2024, stateAbbr: 'VT', erratumId: 'VALID_INTRA_COUNTY', cause: 'rows' }, swaps), true);
  assert.equal(staysInOneCounty({ year: 2024, stateAbbr: 'VT', erratumId: 'VALID_INTRA_COUNTY', cause: 'size' }, swaps), false);
});

test("A town's page tells the errors that name it, and not its neighbors' or its state's", async () => {
  const told = async (id: string, year: number) => (await getTownDetail(id, year))!.errata.filter((e) => !e.shownInNotice).map((e) => e.issue);
  // The survey has each of these two towns under the other's code. We put them right, so both pages say so.
  for (const id of ['2301955225', '2303155085']) assert.match((await told(id, 2024)).join(' '), /Old Town and Old Orchard Beach stand under each other's place code.* we list each town under its own code/);
  // Alton is in the same county as Old Town.
  assert.deepEqual(await told('2301901115', 2024), []);
  // An error in a number that the page has is in the notice at its top, and isn't told twice.
  const essex = (await getTownDetail('5000724175', 2024))!;
  assert.ok(essex.heldBack!.erratumIds.length > 0);
  assert.ok(essex.errata.every((e) => e.shownInNotice), JSON.stringify(essex.errata));
  // A new page can get an answer that an older version of the site saved, without this list.
  const { errata: _, ...saved } = essex;
  assert.deepEqual(readTownDetail(saved as TownDetailResponse).errata, []);
  // Non-10-digit towns in corrections.csv (WI_*, IL_BOARD_*) still get their town-scoped known errors.
  assert.match((await told('WI_00950', 2014)).join(' '), /zero|0|military and overseas/i);
  assert.match((await told('IL_BOARD_AURORA', 2014)).join(' '), /zero|0|military and overseas/i);
  // Municipal boards whose 10-digit code does not share a 5-digit prefix with countyFips still match non-corrections errata.
  assert.match((await told('1728326000', 2020)).join(' '), /Election Day|Galesburg|empty/i);
  assert.match((await told('1765000000', 2020)).join(' '), /Election Day|Rockford|empty/i);
  // Superseded IL_2024_FAR_BELOW_USUAL is not duplicated below IL_2024_ROCKFORD_REMOVALS_TOO_LOW on Rockford 2024.
  const rockford2024 = (await getTownDetail('1765000000', 2024))!;
  assert.ok(rockford2024.heldBack?.erratumIds.includes('IL_2024_ROCKFORD_REMOVALS_TOO_LOW'));
  assert.equal(
    rockford2024.errata.some((e) => !e.shownInNotice && /Superseded by IL_2024_ROCKFORD_REMOVALS_TOO_LOW|IL_2024_FAR_BELOW_USUAL/i.test(`${e.item} ${e.issue} ${e.source}`)),
    false,
    JSON.stringify(rockford2024.errata),
  );
  // Planted negative controls: blank, NA, and 5-digit county FIPS never match town errata.
  const allErrata = loadErrata();
  for (const badId of ['', '   ', 'NA', 'na', '23019']) {
    assert.deepEqual(
      errorsOfTown(allErrata, { stateAbbr: 'WI', year: 2014, heldBack: null, countyFips: null, canonicalGeoId: badId }),
      [],
      `badId=${JSON.stringify(badId)}`,
    );
  }
});

test('The example that opens "How do we know?" is the same pair of numbers as on that county\'s page', async () => {
  const store = await getCoreStore();
  const example = officialCountExample(store)!;
  assert.ok(example, 'no county of the newest year uses the state\'s own count');
  const [, , , fips] = example.path.split('/');
  const held = store.countyYearMap.get(`${store.latestYear}:${fips}`)!.heldBack!;
  assert.equal(held.filed!.mail_rejected, example.filed);
  assert.equal(held.official!.mail_rejected, example.official);
  assert.notEqual(example.filed, example.official);
  assert.equal(officialCountExample({ ...store, countiesByYear: new Map() }), null);
  const equalCounty = {
    stateAbbr: 'CA',
    fips: '06017',
    countyName: 'El Dorado County',
    year: 2024,
    heldBack: { filed: { mail_rejected: 864 }, official: { mail_rejected: 864 } },
  } as unknown as NonNullable<ReturnType<typeof store.countiesByYear.get>>[number];
  assert.equal(
    officialCountExample({ latestYear: 2024, statesByAbbr: store.statesByAbbr, countiesByYear: new Map([[2024, [equalCounty]]]) }),
    null,
  );
});

test('exportPostReleaseReviewsCsv sanitizes releaseId in its filename', async () => {
  const base = { count: 0, jsonPath: '/api/post-release-reviews.json', csvPath: '/api/post-release-reviews.csv', rows: [] as const };
  const dirty = await exportPostReleaseReviewsCsv(async () => ({ ...base, releaseId: 'rel/../../a b?cdef123456' }));
  assert.equal(dirty.filename, 'data-and-democracy_post-release-reviews_rel....abcde.csv');
  const empty = await exportPostReleaseReviewsCsv(async () => ({ ...base, releaseId: '///   ???' }));
  assert.equal(empty.filename, 'data-and-democracy_post-release-reviews_unknown.csv');
});
