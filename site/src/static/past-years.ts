// A place's answers for its earlier elections, saved together in one small compressed file.
// Without it the browser has to download every table to show one page for one past year.
// The build packs these files and the browser unpacks them, so both sides live here.

import { fits, type SavedAnswer } from './files';

type Answer = Record<string, unknown>;

/** What an answer says the same for every past year is kept once. Compression can't do that over long distances. */
export interface PastYears {
  shared: Answer;
  years: Record<string, Answer>;
}

const PLACE = /^\/api\/places\/(county|town|state|district)\//;

/** The file with a place's past years, when the address asks for a place in a given year. */
export function pastYearsFile(saved: SavedAnswer): string | null {
  return saved.mustMatch.year && PLACE.test(saved.file) ? saved.file.replace(/\.json$/, '~past.json.gz') : null;
}

export function packYears(answers: ReadonlyMap<number, Answer>): PastYears {
  // Through JSON first, so what is compared is what the browser will read.
  const list = Array.from(answers, ([year, a]): [number, Answer] => [year, JSON.parse(JSON.stringify(a)) as Answer]);
  const first = list[0]?.[1] ?? {};
  const same = (key: string) => {
    const text = JSON.stringify(first[key]);
    return list.every(([, a]) => key in a && JSON.stringify(a[key]) === text);
  };
  const shared = Object.fromEntries(Object.entries(first).filter(([key]) => same(key)));
  const own = (a: Answer) => Object.fromEntries(Object.entries(a).filter(([key]) => !(key in shared)));
  return { shared, years: Object.fromEntries(list.map(([year, a]) => [year, own(a)])) };
}

/** The answer for the year and measure asked for, or null when this file doesn't have it. */
export function answerFrom(past: PastYears, mustMatch: SavedAnswer['mustMatch']): Answer | null {
  const own = Object.hasOwn(past.years, mustMatch.year ?? '') ? past.years[mustMatch.year!] : undefined;
  if (!own) return null;
  const answer = { ...past.shared, ...own };
  return fits(answer, mustMatch) ? answer : null;
}

/** Reads a compressed file. Some hosts unpack it on the way, so this looks at the bytes and not at the name. */
export async function readPacked<T>(bytes: Uint8Array<ArrayBuffer>): Promise<T> {
  const packed = bytes[0] === 0x1f && bytes[1] === 0x8b;
  const body = packed ? new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip')) : bytes;
  return (await new Response(body).json()) as T;
}

export const readPastYears = readPacked<PastYears>;
