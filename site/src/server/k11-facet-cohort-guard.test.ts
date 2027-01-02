/**
 * Planted negative-control tests for stateless k>=11 facet cohort differencing guard.
 */
import assert from 'node:assert/strict';
import test from 'node:test';
import {
  evaluateFacetCohortGuard,
  isVoterPanelK11Dataset,
  sanitizeCohortSearchResponse,
} from './k11-facet-cohort-guard.js';
import { handleApi } from './api-routes.js';
import { createDdkSearchClient } from './ddk-search-client.js';

test('allows pre-verified cohorts and rejects arbitrary cross-filter combinations', () => {
  assert.equal(isVoterPanelK11Dataset('mail-lifecycle-birdie-disparities-k11'), true);
  assert.equal(isVoterPanelK11Dataset('custom-table', 11), true);
  assert.equal(isVoterPanelK11Dataset('dim-state'), false);

  const okCohort = evaluateFacetCohortGuard({
    dataset: 'mail-lifecycle-birdie-disparities-k11',
    filters: { state_abbr: ['NC'], year: ['2024'] },
  });
  assert.deepEqual(okCohort, {
    allowed: true,
    protectedDataset: true,
    cohortId: 'state_year',
    suppressTotals: true,
  });

  const okEnumCohort = evaluateFacetCohortGuard({
    dataset: 'sentinel_voter_churn_k11',
    filters: { state_abbr: ['NC'], cohort_group: ['t0_panel'] },
  });
  assert.equal(okEnumCohort.allowed, true);
  if (okEnumCohort.allowed) assert.equal(okEnumCohort.cohortId, 'state_cohort');

  // Arbitrary cross-filter adding race_group + county_fips must fail closed with 403.
  const crossFilter = evaluateFacetCohortGuard({
    dataset: 'mail-lifecycle-birdie-disparities-k11',
    filters: { state_abbr: ['NC'], year: ['2024'], race_group: ['black_nh'], county_fips: ['37183'] },
  });
  assert.equal(crossFilter.allowed, false);
  if (!crossFilter.allowed) {
    assert.equal(crossFilter.status, 403);
    assert.equal(crossFilter.reason, 'unverified_cross_filter_cohort');
  }

  // Disallowed enum value fails closed.
  const badEnum = evaluateFacetCohortGuard({
    dataset: 'sentinel-voter-churn-k11',
    filters: { state_abbr: ['NC'], cohort_group: ['unlisted_cohort'] },
  });
  assert.equal(badEnum.allowed, false);
  if (!badEnum.allowed) assert.equal(badEnum.reason, 'unverified_cross_filter_cohort');
});

test('blocks multi-value OR unions, date slicing, text+filter intersections, and bad minCellCount', () => {
  const multiVal = evaluateFacetCohortGuard({
    dataset: 'nc-mail-arrival-county-race-k11',
    filters: { year: ['2024', '2026'] },
  });
  assert.equal(multiVal.allowed, false);
  if (!multiVal.allowed) assert.equal(multiVal.reason, 'unverified_multi_value_filter');

  const dateSlice = evaluateFacetCohortGuard({
    dataset: 'ut-nvra-panel-cohorts',
    dateRange: { from: '2024-10-01', to: '2024-10-02' },
  });
  assert.equal(dateSlice.allowed, false);
  if (!dateSlice.allowed) assert.equal(dateSlice.reason, 'unverified_date_slice_cohort');

  const orMatch = evaluateFacetCohortGuard({
    dataset: 'me-absentee-panel-cohorts',
    matching: 'any',
  });
  assert.equal(orMatch.allowed, false);
  if (!orMatch.allowed) assert.equal(orMatch.reason, 'unverified_union_matching');

  const textPlusFilter = evaluateFacetCohortGuard({
    dataset: 'nc-mail-arrival-county-race-k11',
    query: 'Wake',
    filters: { year: ['2024'] },
  });
  assert.equal(textPlusFilter.allowed, false);
  if (!textPlusFilter.allowed) assert.equal(textPlusFilter.reason, 'unverified_query_filter_intersection');

  const dupKey = evaluateFacetCohortGuard({
    dataset: 'nc-mail-arrival-county-race-k11',
    filters: { Year: ['2024'], year: ['2024'] },
  });
  assert.equal(dupKey.allowed, false);
  if (!dupKey.allowed) assert.equal(dupKey.reason, 'duplicate_filter_key');

  const badK = evaluateFacetCohortGuard(
    { dataset: 'dim-state', filters: { State_Abbr: ['NC'] } },
    { minCellCount: 5 },
  );
  assert.equal(badK.allowed, false);
  if (!badK.allowed) assert.equal(badK.reason, 'invalid_min_cell_count');

  // Non-voter-panel table passes through without blocking arbitrary filters.
  const nonPanel = evaluateFacetCohortGuard({
    dataset: 'dim-state',
    filters: { is_territory: ['false'], has_county_election_admin: ['true'] },
  });
  assert.deepEqual(nonPanel, {
    allowed: true,
    protectedDataset: false,
    cohortId: null,
    suppressTotals: false,
  });
});

test('strips totalMatching, facetCounts, and small-count rows on voter-panel responses', () => {
  const sanitized = sanitizeCohortSearchResponse(
    {
      totalMatching: 42,
      total_matching: 42,
      totalCount: 42,
      facetCounts: { race_group: { asian: 4 } },
      results: [
        { title: 'Safe', metadata: { voter_count: 25 } },
        { title: 'Leaky', metadata: { voter_count: 4 } },
      ],
    },
    'ut-nvra-panel-cohorts',
  );
  assert.equal('totalMatching' in sanitized, false);
  assert.equal('total_matching' in sanitized, false);
  assert.equal('totalCount' in sanitized, false);
  assert.equal('facetCounts' in sanitized, false);
  assert.deepEqual(sanitized.results, [{ title: 'Safe', metadata: { voter_count: 25 } }]);

  // Non-panel response is returned unchanged.
  const untouched = { totalMatching: 100, results: [{ title: 'CA', metadata: { count: 1 } }] };
  assert.equal(sanitizeCohortSearchResponse(untouched, 'dim-state'), untouched);
});

test('ddk-search-client and /api/ddk/search enforce cohort guard before outbound calls', async () => {
  let called = 0;
  const client = createDdkSearchClient({
    enabled: true,
    fetchImpl: (async () => {
      called += 1;
      throw new Error('must not reach network on refused cohort');
    }) as typeof fetch,
  });
  const refused = await client.searchRows({
    query: '*',
    dataset: 'mail-lifecycle-birdie-disparities-k11',
    filters: { county_fips: ['37183'], race_group: ['asian_nh'] },
  });
  assert.equal(called, 0);
  assert.equal(refused.ok, false);
  assert.equal(refused.reason, 'unverified_cross_filter_cohort');
  assert.equal(refused.status, 403);

  const apiRefused = await handleApi(
    '/api/ddk/search',
    new URLSearchParams({
      dataset: 'sentinel-voter-churn-k11',
      filter: 'county_fips:32031',
      q: '*',
    }),
  );
  assert.deepEqual(apiRefused && 'status' in apiRefused ? apiRefused.status : null, 403);
  assert.equal(
    apiRefused && 'reason' in apiRefused ? apiRefused.reason : null,
    'unverified_cross_filter_cohort',
  );

  // Warning 4: malformed filter returns 400 on non-panel table and 403 on voter-panel table.
  const badNonPanel = await handleApi(
    '/api/ddk/search',
    new URLSearchParams({ dataset: 'dim-state', filter: 'missing_colon', q: 'NC' }),
  );
  assert.equal(badNonPanel && 'status' in badNonPanel ? badNonPanel.status : null, 400);
  const badPanel = await handleApi(
    '/api/ddk/search',
    new URLSearchParams({ dataset: 'sentinel-voter-churn-k11', filter: 'missing_colon', q: '*' }),
  );
  assert.equal(badPanel && 'status' in badPanel ? badPanel.status : null, 403);
});

test('blocks unfiltered free-text, bad page/matching, prototype dataset, numeric strings, and omitted dataset', () => {
  // 4a: Unfiltered free-text and deep paging blocked on protected voter-panel datasets.
  const freeText = evaluateFacetCohortGuard({
    dataset: 'ut-nvra-panel-cohorts',
    query: 'Salt Lake',
  });
  assert.equal(freeText.allowed, false);
  if (!freeText.allowed) assert.equal(freeText.reason, 'unverified_free_text_query');

  const paged = evaluateFacetCohortGuard({
    dataset: 'ut-nvra-panel-cohorts',
    query: '*',
    page: 2,
  });
  assert.equal(paged.allowed, false);
  if (!paged.allowed) assert.equal(paged.reason, 'unverified_paged_cohort');

  // 4e: Bad page values, normalized matching, and padded/uppercase prototype filter keys.
  for (const badPage of [0, -1, 1.5, Number.NaN]) {
    const res = evaluateFacetCohortGuard({ dataset: 'ut-nvra-panel-cohorts', page: badPage });
    assert.equal(res.allowed, false);
    if (!res.allowed) assert.equal(res.reason, 'unverified_paged_cohort');
  }
  const badMatch = evaluateFacetCohortGuard({
    dataset: 'ut-nvra-panel-cohorts',
    matching: ' ANY ',
  });
  assert.equal(badMatch.allowed, false);
  if (!badMatch.allowed) assert.equal(badMatch.reason, 'unverified_union_matching');

  const protoKey = evaluateFacetCohortGuard({
    dataset: 'ut-nvra-panel-cohorts',
    filters: { ' __PROTO__ ': ['x'] },
  });
  assert.equal(protoKey.allowed, false);
  if (!protoKey.allowed) assert.equal(protoKey.reason, 'forbidden_filter_key');

  // 4c: Prototype dataset key ('constructor') returns clean 403 without throwing.
  const ctorDataset = evaluateFacetCohortGuard(
    { dataset: 'constructor', filters: { year: ['2024'] } },
    { minCellCount: 11 },
  );
  assert.equal(ctorDataset.allowed, false);
  if (!ctorDataset.allowed) assert.equal(ctorDataset.reason, 'unverified_cross_filter_cohort');

  // 4b & 4d: Omitted dataset scans per-row dataset/locator and catches numeric strings & real column names.
  const mixed = sanitizeCohortSearchResponse(
    {
      totalMatching: 50,
      facetCounts: { x: { y: 2 } },
      results: [
        { dataset: 'dim-state', metadata: { count: 1 } },
        { dataset: 'ut-nvra-panel-cohorts', metadata: { removals: '04' } },
        { locator: { dataset: 'nc-mail-arrival-county-race-k11' }, metadata: { ballots_sent: '1e1' } },
        { dataset: 'me-absentee-panel-cohorts', metadata: { ballots_returned: 25 } },
      ],
    },
    undefined,
  );
  assert.equal('totalMatching' in mixed, false);
  assert.equal('facetCounts' in mixed, false);
  assert.deepEqual(mixed.results, [
    { dataset: 'dim-state', metadata: { count: 1 } },
    { dataset: 'me-absentee-panel-cohorts', metadata: { ballots_returned: 25 } },
  ]);
});
