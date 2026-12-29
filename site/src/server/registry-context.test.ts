// Check the county context against older schemas, historical rows and real corrections.
import assert from 'node:assert/strict';
import test from 'node:test';
import { buildSyntheticCountyRecord } from './core-store.js';
import { buildCoreStoreFromTables, PARQUET_TABLE_COLUMNS } from './data-service.js';
import { validateParquetColumns } from './ddk-client.js';
import { hasExcludedLocalAnswers, heldBackForOffice, heldBackForTown } from './held-back.js';
import { buildTopicDetail } from './topic-pages.js';
import {
  extractRegistryMetrics, hasAnyRegistryCount, REGISTRY_COLUMNS, registryLocalContextFacts, registryPartialFeedWarning, registrySources,
} from './registry-context.js';

const milwaukee = { fips: '55079', name: 'Milwaukee County', stateAbbr: 'WI' };
const suffolk = { fips: '25025', name: 'Suffolk County', stateAbbr: 'MA' };
const noCounts = {
  registryPollingSiteCount: null, registryDropboxCount: null, registryEarlyVoteSiteCount: null, registryAdaAccessibleShare: null,
};

test('Synthetic counties have neither registry counts nor city coverage, even for Milwaukee in 2024', () => {
  const store = buildCoreStoreFromTables({});
  for (const meta of [suffolk, milwaukee]) {
    for (const year of [2020, 2022, 2024]) {
      const rec = buildSyntheticCountyRecord(store, meta, year);
      assert.equal(rec.registryIsPartialCountyFeed, false);
      assert.equal(rec.registryCoveredJurisdictionName, null);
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
  assert.equal(rec.registryIsPartialCountyFeed, false);
  assert.equal(rec.registryCoveredJurisdictionName, null);
  assert.equal(hasAnyRegistryCount(rec), false);
  assert.deepEqual(registryLocalContextFacts(rec), []);
  assert.equal(registryPartialFeedWarning(rec), null);
});

test('Equal access keeps the national limitation and counts only Virginia localities with a reported share', async () => {
  const fairfax = { Year: 2024, State_Abbr: 'VA', county_fips_2022: '51059', registry_polling_site_count: 230 };
  const old = await buildTopicDetail(buildCoreStoreFromTables({ mart4: [fairfax] }), 'equal-access');
  assert.ok(old);
  assert.ok(old.about.limitations.some((s) => s.includes('No national record')));
  assert.doesNotMatch(old.about.limitations.join(' '), /Virginia/);

  const store = buildCoreStoreFromTables({ mart4: [
    fairfax,
    { Year: 2024, State_Abbr: 'VA', county_fips_2022: '51013', registry_ada_accessible_share: 0 },
    { Year: 2024, State_Abbr: 'MD', county_fips_2022: '24031', registry_ada_accessible_share: 1 },
    { Year: 2022, State_Abbr: 'VA', county_fips_2022: '51001', registry_ada_accessible_share: 1 },
  ] });
  const page = await buildTopicDetail(store, 'equal-access');
  assert.ok(page);
  assert.match(page.about.limitations.join(' '), /Virginia.*2026.*in 1 locality\./);
});

test('The polling topic mentions city limits only when one of the covered lists is partial', () => {
  const store = buildCoreStoreFromTables({ mart4: [
    { Year: 2024, State_Abbr: 'VA', county_fips_2022: '51059', registry_polling_site_count: 230 },
    { Year: 2024, State_Abbr: 'WI', county_fips_2022: '55079', registry_polling_site_count: 187 },
  ] });
  const county = store.countyYearMap.get('2024:51059')!;
  const city = store.countyYearMap.get('2024:55079')!;
  const full = registrySources([county, { ...city, year: 2022 }]).join(' ');
  assert.match(full, /1 county area\./);
  assert.doesNotMatch(full, /only one city/);
  assert.match(registrySources([county, city]).join(' '), /2 county areas.*only one city/);
});

test('Only Milwaukee polling places cite the saved copy, even if other lists become available', () => {
  const metrics = extractRegistryMetrics({
    county_fips_2022: milwaukee.fips, registry_polling_site_count: 187, registry_dropbox_count: 0, registry_early_vote_site_count: 2,
  }, 2024);
  const facts = registryLocalContextFacts({ ...milwaukee, countyName: milwaukee.name, year: 2024, ...metrics });
  assert.equal(facts.length, 3);
  for (const fact of facts) {
    assert.match(fact.detail, /city of Milwaukee/);
    assert.equal(fact.detail.includes('Dec 24, 2026'), fact.label.startsWith('Polling places'));
  }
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
  assert.equal(hasExcludedLocalAnswers([office], []), true);
  assert.equal(hasExcludedLocalAnswers([], [{ heldBack: town }]), true);
  const cheshire = heldBackForTown(2024, 'CT', '0900914160', 'Cheshire');
  assert.equal(cheshire?.official?.ballots, 17498);
  assert.equal(hasExcludedLocalAnswers([heldBackForOffice(2024, 'CT', '0900914160')], [{ heldBack: cheshire }]), false);
});
