/**
 * Saves the pages of one state after another: the state, its counties and its towns, for every election.
 * They take most of the build's time and don't depend on each other, so `build.ts` runs several of these at once.
 */
import { getDdkCatalog } from '../server/ddk-client.js';
import type { SearchIndex } from '../server/search.js';
import type { StateDetailResponse } from '../server/types.js';
import { townPath } from '../places.js';
import { placeNotes, type PlaceNotes } from './place-notes.js';
import { save, savePastYears, saveTables, type Page } from './save.js';

export interface StateJob {
  stateAbbr: string;
  counties: number;
  towns: NonNullable<SearchIndex['vcus']>;
  years: number[];
}

/** The last message, once no state is left. */
export interface Finish {
  buildId: string;
  releaseId: string;
}

async function saveState({ stateAbbr, towns, years }: StateJob): Promise<Page[]> {
  const pages: Page[] = [];
  const abbr = stateAbbr.toLowerCase();
  const opensWith = new Map<string, number>();
  const savePlace = async <T extends { year: number }>(address: string): Promise<T> => {
    const answer = await save<T>(address);
    opensWith.set(address, answer.year);
    return answer;
  };
  const state = await savePlace<StateDetailResponse>(`/api/places/state/${abbr}`);
  await save(`/api/places/state/${abbr}/vcus`);
  pages.push({ path: `/places/${abbr}`, title: state.stateName, description: state.summarySentence, notes: placeNotes(state), opensWith: `/api/places/state/${abbr}` });
  for (const c of state.countyGrid) {
    const county = await savePlace<PlaceNotes & { summarySentence: string }>(`/api/places/county/${c.fips}`);
    pages.push({ path: `/places/${abbr}/${c.fips}`, title: `${c.countyName}, ${stateAbbr}`, description: county.summarySentence, notes: placeNotes(county), opensWith: `/api/places/county/${c.fips}` });
  }
  for (const t of towns) {
    const address = `/api/places/town/${encodeURIComponent(t.geoId)}`;
    const town = await savePlace<PlaceNotes & { summarySentence: string }>(address);
    pages.push({ path: townPath(t.stateAbbr, t.geoId), title: `${t.name}, ${t.stateAbbr}`, description: town.summarySentence, notes: placeNotes(town), opensWith: address });
  }
  await savePastYears(opensWith, years);
  return pages;
}

async function finish({ buildId, releaseId }: Finish): Promise<void> {
  // Every process reads the catalog itself, and a new release may come out in between.
  if ((await getDdkCatalog()).activeReleaseId !== releaseId) throw new Error('A new data release came out during the build. Run it again.');
  await saveTables(buildId);
}

// Also when the build stopped, so that nothing is written after it.
process.on('disconnect', () => process.exit());
process.on('message', async (message: StateJob | Finish) => {
  if ('stateAbbr' in message) process.send!(await saveState(message));
  else {
    await finish(message);
    process.disconnect();
  }
});
