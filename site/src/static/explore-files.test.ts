import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { gzipSync } from 'node:zlib';
import { resolveRelativeRuntimeImport, runtimeImportSpecifiers } from '../__tests__/imports.js';
import { createStaticTransport } from '../client/transport.js';
import { buildCoreStoreFromTables } from '../server/data-service.js';
import { exploreCsv, exploreData, exploreSheet, exploreYears } from '../server/explore.js';
import { EXPLORE_LEVELS, exploreParams, packSheet, unpackSheet, type ExploreResponse, type PackedSheet } from '../server/explore-sheet.js';
import { createExploreFiles, EXPLORE_INDEX_FILE, sheetFile } from './explore-files.js';
import { savedAnswer } from './files.js';

const STATES = [['IL', '17', 'Illinois'], ['KS', '20', 'Kansas']] as const;
/** Sixty counties in each state. The first one of each took no part in the survey, and has no number. */
const COUNTIES = STATES.flatMap(([abbr, code], s) =>
  Array.from({ length: 60 }, (_, i) => ({ abbr, fips: `${code}${String(2 * i + 1).padStart(3, '0')}`, i, rejected: i === 0 ? null : 50 + 7 * i + 20 * s })),
);
const store = buildCoreStoreFromTables({
  dimStates: STATES.map(([abbr, code, name]) => ({ State_Abbr: abbr, state_fips: code, state_full: name, is_territory: false })),
  dimCounties: COUNTIES.map((c) => ({ county_fips_2022: c.fips, State_Abbr: c.abbr, county_name: `COUNTY ${c.i}` })),
  timeseries: COUNTIES.flatMap((c) =>
    [2024, 2022].map((Year) => ({
      Year, State_Abbr: c.abbr, FIPSCode: `${c.fips}00000`, county_fips: c.fips, regist_tot: 30_000 + c.i, turnout_tot: 20_000, mail_ret: c.rejected && 10_000, mail_rej_tot: c.rejected,
      pollplace_ed_tot: 5 + c.i, turnout_ed: 10_000,
    })),
  ),
  mart2: COUNTIES.flatMap((c) =>
    [2024, 2022].map((Year) => ({ Year, State_Abbr: c.abbr, county_fips_2022: c.fips, eavs_mail_ret: c.rejected && 10_000, eavs_mail_rej_tot: c.rejected, eavs_mail_rejection_rate: c.rejected && c.rejected / 10_000 })),
  ),
  errataRows: [],
  ericTimeline: [],
});

/** What the build saves for this small country, without the marks that come from the published tables. */
function savedFiles(): Map<string, Uint8Array<ArrayBuffer>> {
  const index = { latestYear: store.latestYear, years: exploreYears(store) };
  const files = new Map([[EXPLORE_INDEX_FILE, new TextEncoder().encode(JSON.stringify(index))]]);
  for (const level of EXPLORE_LEVELS) {
    for (const measureKey of ['mail_rejection_rate', 'voters_per_polling_place']) {
      for (const year of index.years[level][measureKey]!) {
        const target = { measureKey, level, year };
        files.set(sheetFile(target), new Uint8Array(gzipSync(JSON.stringify(packSheet(exploreSheet(store, target))))));
      }
    }
  }
  return files;
}
const FILES = savedFiles();

/** A browser with those files, and the list of what it downloaded. */
function browser(change: (file: string) => Response | undefined = () => undefined) {
  const asked: string[] = [];
  const fetchImpl = (async (input) => {
    const file = String(input);
    asked.push(file);
    return change(file) ?? (FILES.has(file) ? new Response(FILES.get(file)) : new Response('', { status: 404 }));
  }) as typeof fetch;
  return { asked, fetchImpl, files: createExploreFiles(fetchImpl) };
}
const query = (text: string) => new URLSearchParams(text);
const asJson = (value: unknown) => JSON.parse(JSON.stringify(value));

test('The browser gives the same answer from a file as the server does from the tables', async () => {
  const { files } = browser();
  const choices = [
    '', 'state=KS', 'state=ks&page=2', 'year=2022', 'year=1999', 'q=county 1', 'q=17003', 'level=state', 'sortBy=name&sortDir=asc', 'sortBy=raw', 'sortBy=margin&sortDir=asc',
    'hideErrata=1', 'minCoverage80=1', 'pageSize=20&page=3', 'compareWith=voters_per_polling_place', 'compareWith=voters_per_polling_place&state=IL&sortBy=compareValue', 'measure=constructor', 'q=nowhere', 'level=town',
  ];
  for (const choice of choices) {
    const q = query(choice);
    assert.deepEqual(asJson(await files.answer(q)), asJson(exploreData(store, exploreParams(q))), choice);
    assert.deepEqual(await files.csv(q), exploreCsv(store, exploreParams(q)), `${choice} as a table`);
  }
});

test('A state has only its own places, and the national ones keep their order', async () => {
  const { files } = browser();
  const [all, kansas] = [await files.answer(query('pageSize=200')), await files.answer(query('state=KS&pageSize=200'))];
  const inKansas = all!.rows.filter((r) => r.id.startsWith('20'));
  assert.deepEqual([all!.totalMatched, kansas!.totalMatched], [120, 60]);
  assert.deepEqual(kansas!.rows, inKansas);
  assert.equal(kansas!.reportedCount, inKansas.filter((r) => r.value !== null).length);
  assert.ok(kansas!.reportedCount > 30 && kansas!.notReportedCount > 0);
});

test('A new order or page needs no new download, and another year needs one file', async () => {
  const { files, asked } = browser();
  await files.answer(query('state=IL'));
  await files.answer(query('state=IL&page=2'));
  await files.answer(query('state=KS&sortBy=name'));
  assert.deepEqual(asked, [EXPLORE_INDEX_FILE, '/api/explore/county/mail_rejection_rate~2024.json.gz']);
  await files.answer(query('state=IL&year=2022'));
  assert.deepEqual(asked.slice(2), ['/api/explore/county/mail_rejection_rate~2022.json.gz']);
});

test('Without its file the page is worked out from the tables, and the file is tried again the next time', async () => {
  let broken = true;
  const { files, fetchImpl } = browser((file) => (broken && file.endsWith('.gz') ? new Response(new Uint8Array([0x1f, 0x8b, 1, 2])) : undefined));
  assert.equal(await files.answer(query('state=IL')), null);
  const get = createStaticTransport({ fetchImpl });
  // This test isn't a static build, so reaching the data engine shows as this error.
  await assert.rejects(get('/api/explore?state=IL'), /browser data engine/);
  broken = false;
  assert.equal((await files.answer(query('state=IL')))!.totalMatched, 60);
  assert.equal((await get<ExploreResponse>('/api/explore?state=IL')).totalMatched, 60);
});

test('A saved sheet keeps the difference between an empty column and one that a row does not have', () => {
  const rows = [{ id: '1', repeatBallots: null }, { id: '2', usesUnusual: true }, { id: '3', repeatBallots: 4 }];
  const sheet = { fixed: {}, filedNames: {}, hasRepeats: true, rows };
  assert.deepEqual(unpackSheet(asJson(packSheet(sheet as never)) as PackedSheet), sheet);
});

test('A rough measure opens by name, from A to Z, and its other orders are not taken for that one', () => {
  const rough = query('measure=disability_turnout_gap&level=state');
  assert.equal(exploreParams(rough).sortDir, undefined);
  const file = (more: string) => savedAnswer('/api/explore', query(`${rough}${more}`))?.file;
  assert.equal(file(''), '/api/explore~level=state~measure=disability_turnout_gap.json');
  assert.equal(file('&sortBy=value&sortDir=desc'), undefined);
});

test('The code that reads these files brings no tables or lists of corrections with it', () => {
  const reached = new Set([path.resolve(import.meta.dirname, 'explore-files.ts')]);
  for (const file of reached) {
    if (!/\.tsx?$/.test(file)) continue;
    for (const specifier of runtimeImportSpecifiers(fs.readFileSync(file, 'utf-8'), file)) {
      const found = resolveRelativeRuntimeImport(file, specifier);
      assert.ok(found, `${specifier} in ${file}`);
      reached.add(found);
    }
  }
  const names = [...reached].map((f) => path.basename(f));
  assert.ok(names.includes('analytics.ts'), 'the imports were followed');
  assert.deepEqual(names.filter((n) => /^(sources|core-store|ddk-client)\.ts$|\.(csv|json)$/.test(n)), []);
});
