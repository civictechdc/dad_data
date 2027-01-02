// Where the data code gets its inputs on a server: live tables, packaged files and the wait-time poller.
// The static site swaps this file for src/static/sources.ts, which has the same exports.

import { loadCsvFile, loadJsonFile, loadSharedCsvFile } from '../csv-data.js';
import { keep, withRetiredMarks } from '../csv-parse.js';

export { mockStore } from '../mock-storage.js';
export { FEED_REGISTRY } from '../poller.js';
export { getDdkCatalog, loadOptionalParquetTable, loadParquetTable } from './ddk-client.js';

/** A rehearsal reads the next release's tables, which have the right numbers already. */
const isRehearsal = () => Boolean(process.env.DAD_REHEARSAL_DIR?.trim());
const retired = (name: string) =>
  isRehearsal() ? [] : loadCsvFile(`until_release/${name}`);

export const loadDoubtfulRows = () => loadCsvFile('doubtful_numbers.csv');
export const loadErrata = keep(
  () => withRetiredMarks(loadCsvFile('upstream_errata.csv'), retired('upstream_errata.csv')),
  isRehearsal,
);
/** Survey numbers that are left out, one line per place. */
export const loadCorrections = keep(
  () => withRetiredMarks(loadCsvFile('corrections.csv'), retired('corrections.csv')),
  isRehearsal,
);
/** ZIP codes and the counties and districts they reach. Built by scripts. */
export const loadZipPlaces = async () => loadCsvFile('zip_places.csv');
/** Adults in each county's part of each congressional district. Built by scripts. */
export const loadCountyDistricts = () => loadCsvFile('county_districts.csv');
/** Each state's certified count for president, from the Federal Election Commission's official results. */
export const loadCertifiedResults = () => loadCsvFile('fec_president.csv');
/** Where the federal survey's own files are, by the name that the list of errors uses. */
export const loadSurveyFiles = () => loadCsvFile('survey_files.csv');
/** How many planted mistakes the survey checks caught, newest test last. */
export const loadCheckTests = () => loadCsvFile('check_tests.csv');
/** How many of the survey's numbers fit the counts that some states publish themselves, newest comparison last. */
export const loadStateFiles = () => loadCsvFile('state_files.csv');
/** Counties with a finding whose election office has been asked. Unlisted counties fail closed as not asked yet. */
export const loadOfficesAsked = () => loadJsonFile<unknown>('offices_asked.json');
export const loadEricTimeline = () => loadCsvFile('eric_membership_timeline.csv');
/** Primary-source corrections applied when tables load on this site (`src/data/table_corrections.csv`). */
export function loadSiteTableCorrections() {
  return loadCsvFile('table_corrections.csv');
}
/** Primary-source corrections baked into published answer tables during the build (`answers/assets/table_corrections.csv`). */
export function loadBuildTableCorrections() {
  return loadSharedCsvFile('table_corrections.csv', 'answers_table_corrections.csv');
}
/** Optional HTTPS `GET /latest` endpoint for the live wait-time poller Worker (`WAIT_TIME_POLLER_LATEST_URL`). */
export const getWaitTimePollerLatestUrl = (): string | null =>
  process.env.WAIT_TIME_POLLER_LATEST_URL?.trim() || null;
