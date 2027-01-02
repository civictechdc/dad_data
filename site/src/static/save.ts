/** Writes the files of the static site. The build and its helpers (`state-worker.ts`) share this. */
import { existsSync } from 'node:fs';
import fs from 'node:fs/promises';
import path from 'node:path';
import { gzipSync } from 'node:zlib';
import { handleApi } from '../server/api-routes.js';
import { loadedTables } from '../server/ddk-client.js';
import { fits, savedAnswer, tableFile, type SavedTable } from './files.js';
import { packYears, pastYearsFile } from './past-years.js';

export const OUT = path.resolve('dist/site');

export interface Page {
  path: string;
  title: string;
  description?: string;
  notes?: string;
  /** The address of the answer that the page opens with. */
  opensWith?: string;
}

export async function write(file: string, body: string | Buffer): Promise<void> {
  const target = path.join(OUT, file);
  await fs.mkdir(path.dirname(target), { recursive: true });
  await fs.writeFile(target, body);
}

/** Asks the site's own code for an answer and saves it under the name the browser will look for. */
export async function save<T>(address: string): Promise<T> {
  const url = new URL(address, 'http://localhost');
  const [result, saved] = [await handleApi(url.pathname, url.searchParams), savedAnswer(url.pathname, url.searchParams)];
  if (!result || !('json' in result)) throw new Error(`No answer for ${address}`);
  if (!saved || Object.keys(saved.mustMatch).length > 0) throw new Error(`The browser would not look for ${address}`);
  await write(saved.file, JSON.stringify(result.json));
  return result.json as T;
}

/**
 * Saves the answers for a place's other elections, one file for each place. The year its page opens with has its own
 * file already: the latest for most, an earlier one for a few towns. Years without an answer are left out.
 * It goes year by year, because places of one state and year share most of the work.
 */
export async function savePastYears(places: ReadonlyMap<string, number>, years: readonly number[]): Promise<void> {
  const files = new Map<string, Map<number, Record<string, unknown>>>();
  for (const year of years) {
    for (const [address, openingYear] of places) {
      if (year === openingYear) continue;
      const url = new URL(`${address}?year=${year}`, 'http://localhost');
      const saved = savedAnswer(url.pathname, url.searchParams);
      const file = saved && pastYearsFile(saved);
      if (!file) throw new Error(`The browser would not look for past years of ${address}`);
      const result = await handleApi(url.pathname, url.searchParams);
      if (!result || !('json' in result) || !fits(result.json, saved.mustMatch)) continue;
      files.set(file, (files.get(file) ?? new Map()).set(year, result.json));
    }
  }
  for (const [file, answers] of files) await write(file, gzipSync(JSON.stringify(packYears(answers))));
}

/** Saves every table read so far, for what the browser works out itself. Another process may have saved some already. */
export async function saveTables(buildId: string): Promise<void> {
  for (const { key, rows, columns } of loadedTables()) {
    const file = tableFile(buildId, key);
    if (existsSync(path.join(OUT, file))) continue;
    const names = rows.length > 0 ? Object.keys(rows[0] ?? {}) : columns;
    const table: SavedTable = { rowCount: rows.length, columns: Object.fromEntries(names.map((c) => [c, rows.map((r) => r[c] ?? null)])) };
    await write(file, JSON.stringify(table));
  }
}
