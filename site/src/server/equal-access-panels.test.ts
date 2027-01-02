import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore, CountyYearRecord } from './core-store.js';
import { buildCoreStoreFromTables } from './data-service.js';
import {
  countyLanguageHelp,
  equalAccessOverview,
  equalAccessPanels,
  formatTribalLandValue,
  languageTowns,
  OTHER_TRIBES,
  plainLanguage,
} from './equal-access-panels.js';

test('formatTribalLandValue handles sub-1%, zero water-only, null, and >=1% shares honestly', () => {
  assert.equal(formatTribalLandValue(null, null), null);
  assert.equal(formatTribalLandValue(null, 0.25), null);
  assert.equal(formatTribalLandValue(false, 0), 'None');
  assert.equal(formatTribalLandValue(false, null), 'None');
  assert.equal(formatTribalLandValue(true, null), 'Yes');
  // Sully County SD (46119): AIANNH overlap on water boundary with 0 land share.
  assert.equal(formatTribalLandValue(true, 0), 'Water boundary only');
  // Bridgeport CT (09120): tiny share under 0.1%.
  assert.equal(formatTribalLandValue(true, 0.00023), 'Under 0.1% of the land');
  // Southeastern CT (09180) and Dixon County NE: 0.5% <= share < 1% must never round up to "1%".
  assert.equal(formatTribalLandValue(true, 0.00671), '0.6% of the land');
  assert.equal(formatTribalLandValue(true, 0.00985), '0.9% of the land');
  assert.equal(formatTribalLandValue(true, 0.0099999), '0.9% of the land');
  assert.equal(formatTribalLandValue(true, 0.001), '0.1% of the land');
  // At or above 1%: clean whole-percent formatting.
  assert.equal(formatTribalLandValue(true, 0.01), '1% of the land');
  assert.equal(formatTribalLandValue(true, 0.154), '15% of the land');
  assert.equal(formatTribalLandValue(true, 1), '100% of the land');
});

test('plainLanguage normalizes legal Census names and OTHER_TRIBES matches grouped entries', () => {
  assert.equal(plainLanguage('Hispanic'), 'Spanish');
  assert.equal(plainLanguage('Navajo alone or in combination'), 'Navajo');
  assert.equal(plainLanguage('All other American Indian tribes'), 'Other American Indian languages');
  assert.equal(
    plainLanguage('All other American Indian tribes alone or in combination'),
    'Other American Indian languages',
  );
  assert.equal(OTHER_TRIBES.test('All other American Indian tribes'), true);
  assert.equal(OTHER_TRIBES.test('Navajo'), false);
});

test('equalAccessOverview and equalAccessPanels reconcile language counts and sort/pluralize missing states', () => {
  const languageHelp = [
    ...Array.from({ length: 12 }, (_, i) => ({
      LEVEL: 'County', ST: '06', CNTY: String(i).padStart(3, '0'),
      NAMELSAD: `County ${i}`, LANGUAGE: 'Hispanic', determination_year: 2021,
    })),
    ...Array.from({ length: 11 }, (_, i) => ({
      LEVEL: 'County', ST: '04', CNTY: String(i).padStart(3, '0'),
      NAMELSAD: `Tribe County ${i}`, LANGUAGE: 'All other American Indian tribes', determination_year: 2021,
    })),
    ...Array.from({ length: 10 }, (_, idx) =>
      Array.from({ length: 10 - idx }, (_, j) => ({
        LEVEL: 'County', ST: '36', CNTY: String(idx * 20 + j).padStart(3, '0'),
        NAMELSAD: `Place ${idx}-${j}`, LANGUAGE: `Lang ${idx}`, determination_year: 2021,
      })),
    ).flat(),
  ];

  const store = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'CT', state_full: 'Connecticut', state_fips: '09', is_territory: false, eavs_reporting_grain: 'municipality' },
      { State_Abbr: 'CA', state_full: 'California', state_fips: '06', is_territory: false, eavs_reporting_grain: 'county' },
      { State_Abbr: 'AK', state_full: 'Alaska', state_fips: '02', is_territory: false, eavs_reporting_grain: 'statewide' },
      { State_Abbr: 'DE', state_full: 'Delaware', state_fips: '10', is_territory: false, eavs_reporting_grain: 'statewide' },
      { State_Abbr: 'RI', state_full: 'Rhode Island', state_fips: '44', is_territory: false, eavs_reporting_grain: 'municipality' },
      { State_Abbr: 'ME', state_full: 'Maine', state_fips: '23', is_territory: false, eavs_reporting_grain: 'municipality' },
    ],
    mart4: [
      { Year: 2024, State_Abbr: 'CT', county_fips_2022: '09180', county_name: 'Southeastern Connecticut' },
      { Year: 2024, State_Abbr: 'CA', county_fips_2022: '06073', county_name: 'San Diego County' },
      { Year: 2024, State_Abbr: 'AK', county_fips_2022: '02000', county_name: 'Alaska' },
      { Year: 2024, State_Abbr: 'DE', county_fips_2022: '10001', county_name: 'Kent County' },
      { Year: 2024, State_Abbr: 'RI', county_fips_2022: '44001', county_name: 'Bristol County' },
      { Year: 2024, State_Abbr: 'ME', county_fips_2022: '23001', county_name: 'Androscoggin County' },
    ],
    mart7: [
      { Year: 2024, State_Abbr: 'CT', county_fips_2022: '09180', has_aiannh_overlap: true, aiannh_land_area_share: 0.00671 },
      { Year: 2024, State_Abbr: 'CA', county_fips_2022: '06073', has_aiannh_overlap: true, aiannh_land_area_share: 0.12 },
    ],
    languageHelp,
  });

  const counties = [...store.countyYearMap.values()].filter((c) => c.year === 2024);
  const overview = equalAccessOverview(store, 2024, counties);
  const panels = equalAccessPanels(store, 2024, counties);

  const langKpi = overview.kpis.find((k) => k.label === 'Named languages covered')!;
  assert.equal(langKpi.value, '11');
  const langPanel = panels.find((p) => p.id === 'languages')!;
  assert.equal(
    langPanel.note,
    '9 of the 11 named languages appear above, along with one entry for all other American Indian languages. The other 2 named languages are on the list for 2 places or fewer.',
  );

  const tribalPanel = panels.find((p) => p.id === 'tribal-land')!;
  const ctRow = tribalPanel.table!.rows.find((r) => r[0]!.text === 'Connecticut')!;
  assert.equal(ctRow[1]!.sort, 1);
  assert.equal(ctRow[2]!.sort, 0);
  assert.match(tribalPanel.note!, /States with no tribal land aren't shown\./);
  assert.match(
    tribalPanel.note!,
    /Alaska and Delaware aren't listed, because they report as one office for the whole state\./,
  );
  assert.match(tribalPanel.note!, /We have no number for Maine and Rhode Island\./);

  // Singular verb check when only one statewide-reporting state is missing.
  store.statesByAbbr.delete('DE');
  const singularNote = equalAccessPanels(store, 2024, counties).find((p) => p.id === 'tribal-land')!.note!;
  assert.match(singularNote, /Alaska isn't listed, because it reports as one office for the whole state\./);
});

test('a county page tells help in the whole county from help in some of its cities and towns', () => {
  const store = {
    languageHelp: [
      { LEVEL: 'County', ST: '06', CNTY: '073', LANGUAGE: 'Hispanic' },
      { LEVEL: 'County', ST: '06', CNTY: '073', LANGUAGE: 'Vietnamese alone or in combination' },
      { LEVEL: 'State', ST: '06', CNTY: '000', LANGUAGE: 'Hispanic' },
      { LEVEL: 'MCD', ST: '55', CNTY: '000', LANGUAGE: 'Hispanic' },
    ],
  } as unknown as CoreStore;
  const help = (fips: string, row: Record<string, any>) => countyLanguageHelp(store, { fips, languageTowns: languageTowns(row) } as CountyYearRecord);
  const some = (vra_sec203_covered_mcd_count: number, vra_sec203_covered_places?: string, vra_sec203_languages?: string) =>
    ({ vra_sec203_scope: 'mcd_subset', vra_sec203_covered_mcd_count, vra_sec203_covered_places, vra_sec203_languages });

  assert.deepEqual(help('06073', { vra_sec203_scope: 'county' }), { value: 'Spanish and Vietnamese', detail: 'Federal law, for the whole county' });
  // Prefer mart_7 vra_sec203_languages for whole-county coverage when present (including counties absent from store.languageHelp).
  assert.deepEqual(
    help('06073', { vra_sec203_scope: 'county', vra_sec203_languages: 'Filipino; Hispanic' }),
    { value: 'Filipino and Spanish', detail: 'Federal law, for the whole county' },
  );
  assert.deepEqual(
    help('09110', { vra_sec203_scope: 'county', vra_sec203_languages: 'Hispanic' }),
    { value: 'Spanish', detail: 'Federal law, for the whole county' },
  );
  // Partial synthetic row without mcd_count falls back to 0 rather than NaN.
  assert.equal(languageTowns({ vra_sec203_scope: 'mcd_subset' })?.count, 0);
  // California is on the list as a state, which doesn't reach a county that the list leaves out.
  assert.deepEqual(help('06003', { vra_sec203_scope: 'none' }), { value: 'Not required', detail: 'Federal law' });
  assert.deepEqual(help('55079', some(2, 'Milwaukee city; West Milwaukee village', 'Hispanic')), {
    value: 'Only in the city of Milwaukee and the village of West Milwaukee',
    detail: 'Federal law requires help in Spanish there, not in the whole county',
  });
  assert.equal(help('25021', some(2, 'Quincy city; Randolph Town city')).value, 'Only in the city of Quincy and the city of Randolph');
  assert.equal(help('26159', some(1, 'Covert township')).value, 'Only in Covert Township');
  assert.deepEqual(help('55053', some(7, Array(7).fill('Adams town').join('; '), 'All other American Indian tribes alone or in combination')), {
    value: 'Only in 7 of its cities and towns',
    detail: 'Federal law requires help in American Indian languages there, not in the whole county',
  });
  // A release without the names still says that it isn't the whole county.
  assert.deepEqual(help('55079', some(2)), { value: 'Only in 2 of its cities and towns', detail: 'Federal law, for part of the county' });
  assert.equal(help('26163', some(1)).value, 'Only in one of its cities and towns');
  // The list is from 2021, so an earlier year says nothing.
  assert.equal(help('06073', { vra_sec203_scope: null }).value, null);
});
