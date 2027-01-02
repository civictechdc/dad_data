// Builds the compact search index consumed by the API and static site.

import { normalizeVcuSearchBaseName } from './analytics.js';
import { is50StateOrDc, type CoreStore } from './core-store.js';
import { allDistricts } from './districts.js';
import { yearSpan } from './narrative.js';
import { districtPath } from '../places.js';
import { buildQuestionOverviews } from './question-pages.js';
import { loadSearchAnswers, type SearchAnswerEntry } from './search-answers.js';
import type { SearchIndex } from './search.js';
import { TOPICS } from './topics.js';
import type { DistrictSummary, VcuJurisdictionRow } from './types.js';
import { toCardSummary } from './views.js';

export async function buildSearchIndex(
  store: CoreStore,
  loadDistricts: (store: CoreStore) => Promise<DistrictSummary[]> = allDistricts,
  loadAnswers: (store: CoreStore) => Promise<SearchAnswerEntry[]> = async () => [],
): Promise<SearchIndex> {
  const latestVcuByGeoId = new Map<string, VcuJurisdictionRow>();
  for (const v of store.vcuRows) {
    if (!is50StateOrDc(store, v.stateAbbr)) continue;
    const prev = latestVcuByGeoId.get(v.canonicalGeoId);
    if (!prev || v.year > prev.year) {
      latestVcuByGeoId.set(v.canonicalGeoId, v);
    }
  }
  const vcus = Array.from(latestVcuByGeoId.values()).map((v) => {
    const parentFips = v.countyFips ?? v.primaryCountyFips ?? null;
    const parentCounty = parentFips ? store.countiesByFips.get(parentFips)?.name ?? null : null;
    return {
      name: v.jurisdictionName,
      base: normalizeVcuSearchBaseName(v.jurisdictionName),
      ...(v.surveyName && { surveyName: v.surveyName }),
      stateAbbr: v.stateAbbr,
      geoId: v.canonicalGeoId,
      grain: v.vcuAdminGrain,
      parentCounty,
      isMultiCounty: v.isMultiCountyVcu,
      voters: v.registeredVoters,
    };
  });
  // One county, one size: its newest count of voters.
  const votersByFips = new Map<string, { year: number; voters: number }>();
  for (const [year, rows] of store.countiesByYear) {
    for (const c of rows) if (c.groupVoters !== null && year > (votersByFips.get(c.fips)?.year ?? 0)) votersByFips.set(c.fips, { year, voters: c.groupVoters });
  }
  const districts = (await loadDistricts(store)).map((d) => ({
    code: d.code,
    stateAbbr: d.stateAbbr,
    name: d.name,
    path: districtPath(d.stateAbbr, d.code),
  }));
  const topics = TOPICS.map((t) => ({
    slug: t.slug,
    name: t.name,
    title: t.title,
    shortDesc: t.shortDesc,
    sources: t.sources,
    path: `/topics/${t.slug}`,
  }));

  return {
    yearSpan: yearSpan(store.availableYears),
    states: Array.from(store.statesByAbbr.values())
      .filter((st) => !st.isTerritory)
      .map((st) => ({ name: st.name, abbr: st.abbr })),
    counties: Array.from(store.countiesByFips.values()).map((c) => ({
      name: c.name,
      stateAbbr: c.stateAbbr,
      fips: c.fips,
      voters: votersByFips.get(c.fips)?.voters ?? null,
    })),
    vcus,
    districts,
    topics,
    answers: await loadAnswers(store),
    findings: store.findings.map((f) => ({
      card: toCardSummary(f),
      text: `${f.title} ${f.subtitle} ${f.placeName} ${f.questionTitle}`,
    })),
    questions: buildQuestionOverviews(store),
    datasets: store.catalog.datasets.map((d) => ({
      alias: d.alias,
      name: d.name,
      layer: d.layer,
      rows: d.rows,
      description: d.description,
    })),
  };
}

/** Building it opens every topic page, so each store's index is built once. */
const searchIndexes = new WeakMap<CoreStore, Promise<SearchIndex>>();

export function getSearchIndex(
  store: CoreStore,
  loadDistricts: (store: CoreStore) => Promise<DistrictSummary[]> = allDistricts,
  loadAnswers: (store: CoreStore) => Promise<SearchAnswerEntry[]> = loadSearchAnswers,
): Promise<SearchIndex> {
  const cached = searchIndexes.get(store);
  if (cached) return cached;
  const index = buildSearchIndex(store, loadDistricts, loadAnswers);
  searchIndexes.set(store, index);
  index.catch(() => {
    if (searchIndexes.get(store) === index) searchIndexes.delete(store);
  });
  return index;
}
