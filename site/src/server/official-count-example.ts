import type { CoreStore } from './core-store.js';

/** One county where the site uses the state's own count, for the opening of "How do we know?". */
export interface OfficialCountExample {
  path: string;
  place: string;
  year: number;
  /** What the federal survey file has. */
  filed: number;
  /** The state's own count, which the site's rates use. */
  official: number;
}

/** Of the newest year's counties whose rejected mail ballots the state counts otherwise, the one with the widest gap. */
export function officialCountExample(store: Pick<CoreStore, 'countiesByYear' | 'latestYear' | 'statesByAbbr'>): OfficialCountExample | null {
  const found = (store.countiesByYear.get(store.latestYear) ?? []).flatMap((c) => {
    const [filed, official] = [c.heldBack?.filed?.mail_rejected, c.heldBack?.official?.mail_rejected];
    if (filed === undefined || official === undefined || filed === official) return [];
    return [{ path: `/places/${c.stateAbbr.toLowerCase()}/${c.fips}`, place: `${c.countyName}, ${store.statesByAbbr.get(c.stateAbbr)?.name ?? c.stateAbbr}`, year: c.year, filed, official }];
  });
  return found.sort((a, b) => Math.abs(b.filed - b.official) - Math.abs(a.filed - a.official) || a.path.localeCompare(b.path))[0] ?? null;
}
