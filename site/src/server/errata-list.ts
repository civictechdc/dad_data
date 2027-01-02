// The list of known errors on "How we know": finding the entries about a place. Shared by server and browser.

import { STATE_ABBR_BY_NAME, STATE_NAME_BY_ABBR } from '../places.js';
import type { Office } from './offices.js';

type Entry = Readonly<Record<string, string>>;

/** Adds the names of the offices that an entry is about. The entry itself has only their codes. */
export function withOfficeNames<T extends Entry>(errata: readonly T[], officesByStateYear: ReadonlyMap<string, readonly Office[]>): Array<T & { offices: string }> {
  const names = new Map<string, string>();
  for (const o of [...officesByStateYear.values()].flat().sort((a, b) => a.year - b.year)) names.set(`${o.stateAbbr}:${o.code}`, o.name);
  return errata.map((e) => {
    const found = (e.places ?? '').split(';').map((code) => names.get(`${e.state_abbr}:${code.trim()}`));
    return { ...e, offices: [...new Set(found.filter(Boolean))].join(';') };
  });
}

const plain = (text: string | undefined) => ` ${(text ?? '').toLowerCase().replace(/[\u2018\u2019'.]/g, '').replace(/[^a-z0-9]+/g, ' ').trim()}`;

/** What the filter looks in. Kept, because it looks again at every letter that a reader types. */
const texts = new WeakMap<Entry, string>();
function textOf(entry: Entry): string {
  let text = texts.get(entry);
  if (text === undefined) texts.set(entry, (text = plain(entry.offices) + plain(entry.evidence_summary)));
  return text;
}

/** A state's code or whole name, as its code. */
const stateOf = (words: string): string | undefined =>
  STATE_NAME_BY_ABBR.has(words.toUpperCase()) ? words.toUpperCase() : Object.entries(STATE_ABBR_BY_NAME).find(([name]) => plain(name).trim() === words)?.[1];

/** Splits "Fulton County, GA" into the office and its state. */
function readPlace(typed: string): { name: string; state?: string } {
  const words = plain(typed).trim().split(' ');
  for (let n = Math.min(words.length, 3); n >= 1; n--) {
    const state = stateOf(words.slice(-n).join(' '));
    if (state) return { name: words.slice(0, -n).join(' '), state };
  }
  return { name: words.join(' ') };
}

/** The entry's offices with the name that a reader typed. */
export function officesNamed(entry: Entry, typed: string): string[] {
  const { name } = readPlace(typed);
  return name ? (entry.offices ?? '').split(';').filter((o) => plain(o).includes(` ${name}`)) : [];
}

/** Whether an entry is about the place a reader typed: a state, an office, or both, as in "Fulton County, GA". */
export function isAboutPlace(entry: Entry, typed: string): boolean {
  const { name, state } = readPlace(typed);
  const isNamed = (words: string) => textOf(entry).includes(` ${words}`);
  if (!name && !state) return true;
  if (!state) return isNamed(name);
  // Many counties have the name of a state, such as Washington.
  if (!name) return entry.state_abbr === state || (typed.trim().length > 2 && isNamed(plain(typed).trim()));
  return entry.state_abbr === state && (entry.scope === 'statewide' || isNamed(name));
}
