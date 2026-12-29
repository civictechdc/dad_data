// Check the county context against older schemas, historical rows and real corrections.
import assert from 'node:assert/strict';
import test from 'node:test';
import { buildSyntheticCountyRecord } from './core-store.js';
import { buildCoreStoreFromTables, PARQUET_TABLE_COLUMNS } from './data-service.js';
import { validateParquetColumns } from './ddk-client.js';
import { heldBackForOffice, heldBackForTown, partialAnswersNote } from './held-back.js';
import {
  extractRegistryMetrics, hasAnyRegistryCount, REGISTRY_COLUMNS, registryLocalContextFacts, registryPartialFeedWarning,
} from './registry-context.js';

const milwaukee = { fips: '55079', name: 'Milwaukee County', stateAbbr: 'WI' };
const suffolk = { fips: '25025', name: 'Suffolk County', stateAbbr: 'MA' };
const noCounts = {
  registryPollingSiteCount: null, registryDropboxCount: null, registryEarlyVoteSiteCount: null, registryAdaAccessibleShare: null,
};

test('Synthetic counties have no registry counts and only known cities have a partial list from 2024 on', () => {
  const store = buildCoreStoreFromTables({});
  for (const meta of [suffolk, milwaukee]) {
    for (const year of [2020, 2022, 2024]) {
      const rec = buildSyntheticCountyRecord(store, meta, year);
      const partial = meta === milwaukee && year === 2024;
      assert.equal(rec.registryIsPartialCountyFeed, partial);
      assert.equal(rec.registryCoveredJurisdictionName, partial ? 'Milwaukee' : null);
      for (const key of Object.keys(noCounts) as (keyof typeof noCounts)[]) assert.equal(rec[key], null);
      assert.equal(registryPartialFeedWarning(rec), null);
    }
  }
});

test('Older releases can omit registry columns without losing the survey or showing an orphan warning', () => {
  const alias = 'mart-4-polling-access-voter-exp';
  const requested = [...PARQUET_TABLE_COLUMNS[alias]];
  const old = requested.filter((c) => !c.startsWith('registry_'));
  const options = { optionalColumns: [...REGISTRY_COLUMNS] };
  assert.deepEqual(validateParquetColumns(alias, old, requested, options), old);
  assert.throws(() => validateParquetColumns(alias, old.slice(1), requested, options), /missing required column.*Year/);

  const store = buildCoreStoreFromTables({
    mart4: [{ Year: 2024, State_Abbr: 'WI', county_fips_2022: '55079', registry_is_partial_county_feed: true, registry_covered_jurisdiction_name: 'Milwaukee' }],
  });
  const rec = store.countyYearMap.get('2024:55079')!;
  assert.equal(rec.registryIsPartialCountyFeed, true);
  assert.equal(hasAnyRegistryCount(rec), false);
  assert.deepEqual(registryLocalContextFacts(rec), []);
  assert.equal(registryPartialFeedWarning(rec), null);
});

test('Even a populated 2022 row cannot show 2026 counts, city warnings or an accessibility share', () => {
  const row = {
    county_fips_2022: '55079', registry_is_partial_county_feed: true, registry_covered_jurisdiction_name: 'Milwaukee',
    registry_polling_site_count: 187, registry_dropbox_count: 5, registry_early_vote_site_count: 2, registry_ada_accessible_share: 1,
  };
  assert.deepEqual(extractRegistryMetrics(row, 2022), {
    ...noCounts, registryIsPartialCountyFeed: false, registryCoveredJurisdictionName: null,
  });
  const stale = { ...milwaukee, countyName: milwaukee.name, year: 2022, ...extractRegistryMetrics(row, 2024) };
  assert.deepEqual(registryLocalContextFacts(stale), []);
  assert.equal(registryPartialFeedWarning(stale), null);
});

test('Each city count carries its scope, including a reported zero, and a missing count stays absent', () => {
  for (const [fips, stateAbbr, countyName, city] of [
    ['25017', 'MA', 'Middlesex County', 'Cambridge'], ['26163', 'MI', 'Wayne County', 'Detroit'],
  ] as const) {
    const metrics = extractRegistryMetrics({ county_fips_2022: fips, registry_dropbox_count: 0, registry_early_vote_site_count: 3 }, 2024);
    const rec = { fips, year: 2024, stateAbbr, countyName, ...metrics };
    assert.equal(hasAnyRegistryCount(rec), true);
    const facts = registryLocalContextFacts(rec);
    assert.deepEqual(facts.map((f) => f.value), ['0', '3']);
    for (const f of facts) {
      assert.ok(f.detail.includes(city) && f.detail.includes(countyName));
      assert.doesNotMatch(f.detail, /saved/i);
    }
    assert.equal(registryPartialFeedWarning({ ...rec, registryIsPartialCountyFeed: false }), null);
  }
});

test('A local exclusion can appear on either list, while an official replacement leaves no missing answer', () => {
  const office = heldBackForOffice(2024, 'CT', '0900174190');
  const town = heldBackForTown(2024, 'CT', '0900174190', 'Stratford');
  assert.match(partialAnswersNote('Greater Bridgeport', [office], []), /left out because we found them wrong/);
  assert.match(partialAnswersNote('Greater Bridgeport', [], [{ heldBack: town }]), /left out because we found them wrong/);
  const cheshire = heldBackForTown(2024, 'CT', '0900914160', 'Cheshire');
  assert.equal(cheshire?.official?.ballots, 17498);
  assert.match(partialAnswersNote('South Central Connecticut', [heldBackForOffice(2024, 'CT', '0900914160')], [{ heldBack: cheshire }]), /skipped individual survey questions/);
});
