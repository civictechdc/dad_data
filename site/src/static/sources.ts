// Where the data code gets its inputs on the static site: files saved when the site was built.
// Replaces src/server/sources.ts and has the same exports.

import answersTableCorrectionsCsv from '../../../answers/assets/table_corrections.csv?raw';
import doubtfulCsv from '../../../answers/assets/doubtful_numbers.csv?raw';
import correctionsCsv from '../../../answers/assets/corrections.csv?raw';
import checkTestsCsv from '../../../answers/assets/check_tests.csv?raw';
import stateFilesCsv from '../../../answers/assets/state_files.csv?raw';
import countyDistrictsCsv from '../data/county_districts.csv?raw';
import ericCsv from '../data/eric_membership_timeline.csv?raw';
import certifiedCsv from '../data/fec_president.csv?raw';
import siteTableCorrectionsCsv from '../data/table_corrections.csv?raw';
import surveyFilesCsv from '../data/survey_files.csv?raw';
import errataCsv from '../../../answers/assets/upstream_errata.csv?raw';
import retiredCorrectionsCsv from '../../../answers/assets/until_release/corrections.csv?raw';
import retiredErrataCsv from '../../../answers/assets/until_release/upstream_errata.csv?raw';
import feeds from '../data/feeds.json';
import officesAsked from '../data/offices_asked.json';
import { keep, parseCsv, withRetiredMarks } from '../csv-parse';
import type { FeedRegistry } from '../normalize';
import { tableKey, type DdkCatalogState } from '../server/catalog';
import type { LoadParquetOptions } from '../server/ddk-client';
import { catalogFile, tableFile, type SavedTable } from './files';
import { loadNewVersion } from './new-version';

declare const __BUILD_ID__: string;

export { mockStore } from '../mock-storage';
export const FEED_REGISTRY = feeds as unknown as FeedRegistry;
export const loadDoubtfulRows = () => parseCsv(doubtfulCsv);
export const loadErrata = keep(() => withRetiredMarks(parseCsv(errataCsv), parseCsv(retiredErrataCsv)));
export const loadCorrections = keep(() => withRetiredMarks(parseCsv(correctionsCsv), parseCsv(retiredCorrectionsCsv)));
/** The browser never needs the whole list: every group of ZIP codes has a saved answer. */
export const loadZipPlaces = async (): Promise<Array<Record<string, string>>> => {
  throw new Error('ZIP codes are answered from saved files');
};
export const loadCountyDistricts = () => parseCsv(countyDistrictsCsv);
export const loadCertifiedResults = () => parseCsv(certifiedCsv);
export const loadSurveyFiles = () => parseCsv(surveyFilesCsv);
export const loadCheckTests = () => parseCsv(checkTestsCsv);
export const loadStateFiles = () => parseCsv(stateFilesCsv);
export const loadOfficesAsked = (): unknown => officesAsked;
export const loadEricTimeline = () => parseCsv(ericCsv);
export function loadSiteTableCorrections() {
  return parseCsv(siteTableCorrectionsCsv);
}
export function loadBuildTableCorrections() {
  return parseCsv(answersTableCorrectionsCsv);
}
/** Static builds stay in standby unless live wait-time snapshots are injected directly. */
export const getWaitTimePollerLatestUrl = (): string | null => null;

type Row = Record<string, unknown>;

async function getJson<T>(url: string): Promise<T> {
  const res = await fetch(url);
  // A newer build replaced these tables while the page was open.
  if (res.status === 404) loadNewVersion();
  if (!res.ok) throw new Error(`Could not load the data (${res.status})`);
  return (await res.json()) as T;
}

/** Keeps each download, and forgets a failed one so that "Try again" works. */
const downloads = new Map<string, Promise<unknown>>();
function once<T>(key: string, load: () => Promise<T>): Promise<T> {
  let p = downloads.get(key) as Promise<T> | undefined;
  if (!p) {
    p = load();
    downloads.set(key, p);
    p.catch(() => downloads.delete(key));
  }
  return p;
}

export function getDdkCatalog(): Promise<DdkCatalogState> {
  const file = catalogFile(__BUILD_ID__);
  return once(file, async () => {
    const saved = await getJson<Omit<DdkCatalogState, 'tableMap'>>(file);
    // Table names are enough here. The tables themselves come from saved files.
    const tableMap = new Map(
      saved.datasets.map((d) => [d.alias, { url: d.url ?? '', rows: d.rows, sizeBytes: d.sizeBytes, sha256: d.sha256 ?? null }]),
    );
    return { ...saved, tableMap };
  });
}

export function loadParquetTable<T extends Row = Row>(
  tableName: string,
  columns?: string[],
  options?: LoadParquetOptions,
): Promise<T[]> {
  const file = tableFile(__BUILD_ID__, tableKey(tableName, columns, options));
  return once(file, async () => {
    const saved = await getJson<SavedTable>(file);
    if (columns && columns.length > 0) {
      const available = new Set(Object.keys(saved.columns));
      const optional = new Set(options?.optionalColumns ?? []);
      const missing = columns.filter((c) => !available.has(c) && !optional.has(c));
      if (missing.length > 0) {
        throw new Error(
          `Parquet table "${tableName}" is missing required column(s): ${missing.join(', ')}`,
        );
      }
    }
    const cols = Object.entries(saved.columns);
    return Array.from({ length: saved.rowCount }, (_, i) => {
      const row: Row = {};
      for (const [name, values] of cols) row[name] = values[i];
      return row as T;
    });
  });
}

export async function loadOptionalParquetTable<T extends Row = Row>(
  tableName: string,
  columns?: string[],
  options?: LoadParquetOptions,
): Promise<T[]> {
  const catalog = await getDdkCatalog();
  if (!catalog.tableMap.has(tableName)) {
    return [];
  }
  return loadParquetTable<T>(tableName, columns, options);
}
