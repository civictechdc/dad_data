import assert from 'node:assert/strict';
import test from 'node:test';
import type { CatalogDatasetMeta, DdkCatalogState } from './catalog.js';
import { buildCoreStoreFromTables } from './data-service.js';
import { buildDistrictDetail, MATCHED_CONGRESS } from './districts.js';

function makeDistrictCatalog(): DdkCatalogState {
  const mk = (alias: string): CatalogDatasetMeta => {
    const url = `https://example.test/${alias}.parquet`;
    return {
      alias,
      name: alias,
      layer: 'answers',
      description: alias,
      rows: 10,
      sizeBytes: 1024,
      columns: ['State_Abbr', 'Year'],
      columnDetails: [],
      rowMeaning: 'One record.',
      warnings: [],
      technicalNotes: '',
      publishers: [{ name: 'Official Publisher' }],
      madeFrom: [],
      geography: 'United States',
      years: '2024',
      citation: 'Test citation.',
      origin: 'rule',
      subjects: [],
      files: [{ name: `${alias}.parquet`, url, rows: 10, sizeBytes: 1024 }],
      url,
    };
  };
  const datasets = [mk(`dim-cd-${MATCHED_CONGRESS}`), mk('mart-8-cd-rollups-cvr-forensics')];
  return {
    fetchedAt: Date.now(),
    catalogVersion: 'test',
    activeReleaseId: 'test',
    releaseManifestUrl: '',
    datasets,
    tableMap: new Map(
      datasets.map((d) => [d.alias, { url: d.url ?? '', rows: d.rows, sizeBytes: d.sizeBytes, sha256: null, memberCount: 1 }]),
    ),
  };
}

test('range-only split district wording distinguishes single county, town-run single county, and multi-county districts', async () => {
  const store = buildCoreStoreFromTables({
    catalog: makeDistrictCatalog(),
    dimStates: [
      { State_Abbr: 'CA', state_fips: '06', state_full: 'California', is_territory: false },
      { State_Abbr: 'WI', state_fips: '55', state_full: 'Wisconsin', is_territory: false, eavs_reporting_grain: 'municipality' },
    ],
    dimCounties: [
      { county_fips_2022: '06037', State_Abbr: 'CA', county_name: 'Los Angeles County' },
      { county_fips_2022: '06001', State_Abbr: 'CA', county_name: 'Alameda County' },
      { county_fips_2022: '55079', State_Abbr: 'WI', county_name: 'Milwaukee County', is_statistical_county_rollup: true },
    ],
    mart3: [
      { Year: 2024, State_Abbr: 'CA', county_fips_2022: '06037', eavs_regist_tot: 500_000 },
      { Year: 2024, State_Abbr: 'CA', county_fips_2022: '06001', eavs_regist_tot: 300_000 },
      { Year: 2024, State_Abbr: 'WI', county_fips_2022: '55079', eavs_regist_tot: 450_000 },
    ],
    errataRows: [],
    ericTimeline: [],
  });

  const deps = {
    loadParquet: async (table: string) => {
      if (table === `dim-cd-${MATCHED_CONGRESS}`) {
        return [
          { State_Abbr: 'CA', [`cd_geoid_${MATCHED_CONGRESS}`]: '0637', cd_code: '37' },
          { State_Abbr: 'CA', [`cd_geoid_${MATCHED_CONGRESS}`]: '0612', cd_code: '12' },
          { State_Abbr: 'WI', [`cd_geoid_${MATCHED_CONGRESS}`]: '5504', cd_code: '04' },
          { State_Abbr: 'CA', [`cd_geoid_${MATCHED_CONGRESS}`]: '0601', cd_code: '01' },
        ];
      }
      return [
        // County-run single-county split CD (CA-37): also verify row?.counties is read even when now[0] differs
        {
          Year: 2024, congress: MATCHED_CONGRESS, cd_geoid: '0637', metric_name: 'purge_rate',
          n_counties_total: 3, n_split_counties: 2, requires_manski_bounds: true,
          cd_metric_lower: 0.04, cd_metric_weighted_est: 0.06, cd_metric_upper: 0.08,
          cd_metric_point_safe: null, is_retrojected_boundary: false,
        },
        {
          Year: 2024, congress: MATCHED_CONGRESS, cd_geoid: '0637', metric_name: 'mail_rejection_rate',
          n_counties_total: 1, n_split_counties: 1, requires_manski_bounds: true,
          cd_metric_lower: 0.012, cd_metric_weighted_est: 0.018, cd_metric_upper: 0.025,
          cd_metric_point_safe: null, is_retrojected_boundary: false,
        },
        // Town-run single-county split CD (WI-04: 1 county = Milwaukee County, 13 cities/villages)
        {
          Year: 2024, congress: MATCHED_CONGRESS, cd_geoid: '5504', metric_name: 'mail_rejection_rate',
          n_counties_total: 1, n_split_counties: 1, requires_manski_bounds: true,
          cd_metric_lower: 0.01, cd_metric_weighted_est: 0.015, cd_metric_upper: 0.022,
          cd_metric_point_safe: null, is_retrojected_boundary: false,
        },
        // County-run multi-county split CD (CA-12)
        {
          Year: 2024, congress: MATCHED_CONGRESS, cd_geoid: '0612', metric_name: 'mail_rejection_rate',
          n_counties_total: 3, n_split_counties: 2, requires_manski_bounds: true,
          cd_metric_lower: 0.05, cd_metric_weighted_est: 0.06, cd_metric_upper: 0.07,
          cd_metric_point_safe: null, is_retrojected_boundary: false,
        },
        // Peer rows so IQR is wide enough that ranges are shown rather than marked tooWide
        {
          Year: 2024, congress: MATCHED_CONGRESS, cd_geoid: '0601', metric_name: 'mail_rejection_rate',
          n_counties_total: 2, n_split_counties: 0, requires_manski_bounds: false,
          cd_metric_lower: 0.12, cd_metric_weighted_est: 0.12, cd_metric_upper: 0.12,
          cd_metric_point_safe: 0.12, is_retrojected_boundary: false,
        },
        {
          Year: 2024, congress: MATCHED_CONGRESS, cd_geoid: '0601', metric_name: 'purge_rate',
          n_counties_total: 2, n_split_counties: 0, requires_manski_bounds: false,
          cd_metric_lower: 0.20, cd_metric_weighted_est: 0.20, cd_metric_upper: 0.20,
          cd_metric_point_safe: 0.20, is_retrojected_boundary: false,
        },
      ];
    },
    loadOptionalParquet: async () => [],
    loadDistrictParts: () => [
      { county: '06037', district: '0637', adults: '550000' },
      { county: '06001', district: '0612', adults: '500000' },
      { county: '55079', district: '5504', adults: '520000' },
    ],
  };

  const caSingle = await buildDistrictDetail(store, 'CA', '37', 2024, deps);
  assert.ok(caSingle);
  assert.equal(caSingle.offices.kind, 'county');
  const caSingleMail = caSingle.measures.find((m) => m.key === 'mail_rejection_rate')!;
  assert.match(caSingleMail.plainSentence, /The county here is split between districts, so we can't say it more closely\.$/);
  const caSinglePurge = caSingle.measures.find((m) => m.key === 'purge_rate')!;
  assert.match(caSinglePurge.plainSentence, /Some counties here are split between districts, so we can't say it more closely\.$/);

  const wiTown = await buildDistrictDetail(store, 'WI', '4', 2024, deps);
  assert.ok(wiTown);
  assert.equal(wiTown.offices.kind, 'town');
  const wiTownMail = wiTown.measures.find((m) => m.key === 'mail_rejection_rate')!;
  assert.match(wiTownMail.plainSentence, /Some cities and towns here are split between districts, so we can't say it more closely\.$/);
  assert.doesNotMatch(wiTownMail.plainSentence, /The city or town here is split between districts/);

  const caMulti = await buildDistrictDetail(store, 'CA', '12', 2024, deps);
  assert.ok(caMulti);
  assert.equal(caMulti.offices.kind, 'county');
  const caMultiMail = caMulti.measures.find((m) => m.key === 'mail_rejection_rate')!;
  assert.match(caMultiMail.plainSentence, /Some counties here are split between districts, so we can't say it more closely\.$/);
});
