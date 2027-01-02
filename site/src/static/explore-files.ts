// "Chart and compare" on the static site. The build saves a sheet with every place for each measure, level and year.
// The browser downloads one and works out from it what the reader chose: a state, a place, an order, a page.
// Without these files it would need every table first.

import {
  answerExplore,
  EXPLORE_LEVELS,
  exploreParams,
  exploreSheetCsv,
  exploreTarget,
  leavesNoNumber,
  unpackSheet,
  type ExploreLevel,
  type ExploreResponse,
  type ExploreSheet,
  type ExploreTarget,
  type PackedSheet,
} from '../server/explore-sheet';
import { readPacked } from './past-years';

/** Which sheets there are. */
export interface ExploreIndex {
  latestYear: number;
  years: Record<ExploreLevel, Record<string, number[]>>;
}

export const EXPLORE_INDEX_FILE = '/api/explore/sheets.json';
export const sheetFile = ({ level, measureKey, year }: ExploreTarget) => `/api/explore/${level}/${measureKey}~${year}.json.gz`;

/** How many sheets stay in memory. One screen needs up to four: two measures, or one at every level. */
const KEPT = 4;

/** Every answer is null when a file it needs is missing or can't be read. The tables give the same one, only slower. */
export function createExploreFiles(fetchImpl: typeof fetch) {
  const kept = new Map<string, Promise<unknown>>();

  /** Keeps what it read last, so a new order or the next page needs no download. */
  function once<T>(file: string, read: (res: Response) => Promise<T>): Promise<T | null> {
    const loaded =
      (kept.get(file) as Promise<T | null> | undefined) ??
      fetchImpl(file).then(async (res) => (res.ok ? await read(res) : null)).catch(() => null);
    kept.delete(file);
    kept.set(file, loaded);
    for (const old of [...kept.keys()].filter((f) => f !== EXPLORE_INDEX_FILE).slice(0, -KEPT)) kept.delete(old);
    // A failed download is tried again the next time.
    void loaded.then((value) => value === null && kept.get(file) === loaded && kept.delete(file));
    return loaded;
  }

  const sheet = (target: ExploreTarget): Promise<ExploreSheet | null> =>
    once(sheetFile(target), async (res) => unpackSheet(await readPacked<PackedSheet>(new Uint8Array(await res.arrayBuffer()))));

  async function open(query: URLSearchParams) {
    const index = await once(EXPLORE_INDEX_FILE, (res) => res.json() as Promise<ExploreIndex>);
    if (!index) return null;
    const yearsOf = (level: ExploreLevel, key: string) => (Object.hasOwn(index.years[level], key) ? index.years[level][key] : undefined);
    const params = exploreParams(query);
    const { level, measureKey, compareWithKey, year } = exploreTarget(params, yearsOf, index.latestYear);
    const [first, second] = await Promise.all([
      sheet({ level, measureKey, year }),
      compareWithKey ? sheet({ level, measureKey: compareWithKey, year }) : null,
    ]);
    if (!first || (compareWithKey && !second)) return null;
    const otherLevels = EXPLORE_LEVELS.filter((l) => l !== level && yearsOf(l, measureKey)?.includes(year));
    return { params, first, second, others: () => Promise.all(otherLevels.map((l) => sheet({ level: l, measureKey, year }))) };
  }

  return {
    async answer(query: URLSearchParams): Promise<ExploreResponse | null> {
      const found = await open(query);
      if (!found) return null;
      const { params, first, second } = found;
      const others = leavesNoNumber(first, params) ? await found.others() : [];
      return others.every((s) => s !== null) ? answerExplore(first, params, second, others) : null;
    },
    async csv(query: URLSearchParams): Promise<{ filename: string; csv: string } | null> {
      const found = await open(query);
      return found && exploreSheetCsv(found.first, found.params, found.second);
    },
  };
}
