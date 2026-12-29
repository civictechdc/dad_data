// Read the official 2026 lists and describe their coverage on county and topic pages.
// Pure functions shared by the server and the static site.
import { boolVal, cleanNumeric, formatMeasureValue, KNOWN_PARTIAL_COUNTY_REGISTRY_FEEDS, normalizeFips, str } from './analytics.js';
import type { CountyDetailResponse, RegistryMetrics } from './types.js';

const FIRST_REGISTRY_YEAR = 2024;
export const REGISTRY_COLUMNS = [
  'registry_polling_site_count',
  'registry_dropbox_count',
  'registry_early_vote_site_count',
  'registry_ada_accessible_share',
  'registry_is_partial_county_feed',
  'registry_covered_jurisdiction_name',
] as const;

type CountyRegistry = RegistryMetrics & Pick<CountyDetailResponse, 'year' | 'fips' | 'countyName' | 'stateAbbr'>;

export function extractRegistryMetrics(row: Record<string, unknown>, yr: number): RegistryMetrics {
  const list = yr >= FIRST_REGISTRY_YEAR ? row : {};
  const city = KNOWN_PARTIAL_COUNTY_REGISTRY_FEEDS[normalizeFips(list.county_fips_2022)];
  const partial = boolVal(list.registry_is_partial_county_feed) ?? Boolean(city);
  return {
    registryPollingSiteCount: cleanNumeric(list.registry_polling_site_count),
    registryDropboxCount: cleanNumeric(list.registry_dropbox_count),
    registryEarlyVoteSiteCount: cleanNumeric(list.registry_early_vote_site_count),
    registryAdaAccessibleShare: cleanNumeric(list.registry_ada_accessible_share, { maxRate: 1 }),
    registryIsPartialCountyFeed: partial,
    registryCoveredJurisdictionName: partial ? str(list.registry_covered_jurisdiction_name) || city || null : null,
  };
}

export function hasAnyRegistryCount(rec: RegistryMetrics): boolean {
  return rec.registryPollingSiteCount != null || rec.registryDropboxCount != null || rec.registryEarlyVoteSiteCount != null;
}

export function registryPartialFeedWarning(rec: CountyRegistry): string | null {
  if (rec.year < FIRST_REGISTRY_YEAR || !rec.registryIsPartialCountyFeed || !hasAnyRegistryCount(rec)) return null;
  const city = rec.registryCoveredJurisdictionName;
  return `The official 2026 list covers only ${city ? `the city of ${city}` : 'one city'} in ${rec.countyName}.`;
}

export function registryLocalContextFacts(rec: CountyRegistry): CountyDetailResponse['localContext'] {
  if (rec.year < FIRST_REGISTRY_YEAR) return [];
  const facts: CountyDetailResponse['localContext'] = [];
  const warning = registryPartialFeedWarning(rec);
  const snapshot = rec.fips === '55079' ? ' We used a copy saved on Dec 24, 2026. The city gives no update date.' : '';
  const add = (label: string, count: number | null, detail: string) => {
    if (count !== null) facts.push({ label, value: count.toLocaleString('en-US'), detail: (warning ?? detail) + snapshot });
  };
  add('Polling places in official 2026 list', rec.registryPollingSiteCount, 'Election Day polling places, including vote centers.');
  add('Ballot drop boxes in official 2026 list', rec.registryDropboxCount, 'For returning mail ballots.');
  add('Early-voting sites in official 2026 list', rec.registryEarlyVoteSiteCount, 'Includes vote centers that offer early voting.');
  if (rec.stateAbbr === 'VA' && rec.registryAdaAccessibleShare !== null) {
    facts.push({
      label: 'Virginia polling places marked wheelchair-accessible',
      value: formatMeasureValue(rec.registryAdaAccessibleShare, 'percent'),
      detail: `Share of polling places in ${rec.countyName} on Virginia’s official 2026 list.`,
    });
  }
  return facts;
}

export function registrySources(counties: readonly CountyRegistry[]): string[] {
  const covered = counties.filter((c) => c.year >= FIRST_REGISTRY_YEAR && hasAnyRegistryCount(c));
  if (!covered.length) return [];
  return [`Official 2026 lists of polling places, ballot drop boxes or early-voting sites cover ${covered.length} county areas. Some lists cover only one city.`];
}
