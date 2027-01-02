import assert from 'node:assert/strict';
import test from 'node:test';
import {
  erratumMatchesPlace as analyticsErratumMatchesPlace,
  isDataError as analyticsIsDataError,
} from './analytics.js';
import { buildCountyPressKit } from './county-press-kit.js';
import { MEASURE_SPECS } from './core-store.js';
import { buildCoreStoreFromTables } from './data-service.js';
import { erratumMatchesPlace, isDataError, MEASURE_ERRATA_PATTERNS } from './errata-match.js';
import { errorsOfCounty, errorsOfState } from './known-errors.js';
import { whyMissing } from './missing.js';
import { RATES } from './offices.js';
import { buildMissingFinding } from './reporting.js';
import { loadErrata } from './sources.js';

function makeErratum(overrides: Partial<Record<string, string>>): Record<string, string> {
  return {
    state_abbr: 'TX',
    years: '2024',
    scope: 'statewide',
    places: '',
    affected_columns: '',
    evidence_summary: '',
    ...overrides,
  };
}

test('MEASURE_ERRATA_PATTERNS covers every MEASURE_SPECS and RATES key and analytics re-exports exact function', () => {
  const allMeasureKeys = new Set([...Object.keys(MEASURE_SPECS), ...Object.keys(RATES)]);
  const missing = [...allMeasureKeys].filter((key) => !MEASURE_ERRATA_PATTERNS[key]);
  assert.deepEqual(missing, []);
  assert.equal(analyticsErratumMatchesPlace, erratumMatchesPlace);
});

test('previously missed prefix and wildcard columns match their owning measures without false removal flags', () => {
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'prov_rej' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'provisional_rejection_per_1k',
    }),
    true,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'prov_tot;prov_rej' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'provisional_share_rejected',
    }),
    true,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'remov_tot' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'purge_rate',
    }),
    true,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'remov_tot' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'nonvoting_removal_rate',
    }),
    true,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'remov_novote' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'nonvoting_removal_rate',
    }),
    true,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'remov_death' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'nonvoting_removal_rate',
    }),
    false,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'mail_*' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'mail_rejection_rate',
    }),
    true,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'mail_*' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'mail_return_rate',
    }),
    true,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'regist_*' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'turnout_of_registered',
    }),
    true,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'turnout_ed' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'voters_per_polling_place',
    }),
    true,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'turnout_ev' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'voters_per_pollworker',
    }),
    true,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'turnout_*' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'turnout_rate',
    }),
    true,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'pworker_*' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'voters_per_pollworker',
    }),
    true,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'retrn_*' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'uocava_return_rate',
    }),
    true,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'rej_*' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'uocava_rejection_rate',
    }),
    true,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'count_*' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'uocava_rejection_rate',
    }),
    true,
  );
  // Positive planted controls for non-EAVS, reporting_score, and mart-prefixed columns
  for (const [cols, measureKey] of [
    ['spae_direct_wait_mean_minutes', 'wait_minutes'],
    ['cycle4_total_spend_per_active_voter', 'spending_per_voter'],
    ['regist_actv', 'spending_per_voter'],
    ['cps_raked_disability_turnout_rate', 'disability_turnout_gap'],
    ['mail_ret', 'reporting_score'],
    ['medsl_pres_residual_votes', 'no_president_vote_rate'],
    ['uf_vep', 'turnout_rate'],
    ['eavs_cvap_est', 'turnout_rate'],
  ] as const) {
    assert.equal(
      erratumMatchesPlace(makeErratum({ affected_columns: cols }), {
        stateAbbr: 'TX',
        year: 2024,
        measureKey,
      }),
      true,
      `${cols} should match ${measureKey}`,
    );
  }
});

test('unrelated measures do not over-match and UOCAVA/summary guards hold', () => {
  const mailUocavaRemoval = [
    makeErratum({ affected_columns: 'mail_ret;mail_rej_tot', evidence_summary: 'Mail rejection mismatch vs turnout_tot.' }),
    makeErratum({ affected_columns: 'trans_tot;mail_trans_tot;retrn_tot', evidence_summary: 'UOCAVA copied domestic mail_trans_tot.' }),
    makeErratum({ affected_columns: 'remov_tot;remov_novote', evidence_summary: 'Removal counts missing.' }),
  ];
  const isolatedMeasures = [
    'voters_per_polling_place',
    'dropboxes_per_100k',
    'wait_minutes',
    'spending_per_voter',
    'disability_turnout_gap',
    'no_president_vote_rate',
  ];
  for (const erratum of mailUocavaRemoval) {
    for (const measureKey of isolatedMeasures) {
      assert.equal(
        erratumMatchesPlace(erratum, { stateAbbr: 'TX', year: 2024, measureKey }),
        false,
        `${erratum.affected_columns} should not match ${measureKey}`,
      );
    }
  }

  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'mail_ret_dropbox_tot' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'dropboxes_per_100k',
    }),
    false,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: 'dropbox_ed_tot' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'dropboxes_per_100k',
    }),
    true,
  );

  const medsl = makeErratum({
    state_abbr: 'MA',
    years: '2020',
    affected_columns: 'other_votes;total_pres_votes;residual_vote_count;residual_vote_rate',
    evidence_summary: 'MEDSL counts blanks inside other_votes.',
  });
  assert.equal(
    erratumMatchesPlace(medsl, { stateAbbr: 'MA', year: 2020, measureKey: 'no_president_vote_rate' }),
    true,
  );
  assert.equal(
    erratumMatchesPlace(medsl, { stateAbbr: 'MA', year: 2020, measureKey: 'reporting_score' }),
    false,
  );

  const alUocava = makeErratum({
    state_abbr: 'AL',
    affected_columns: 'trans_tot;mail_trans_tot;retrn_tot',
    evidence_summary: 'All counties report UOCAVA trans_tot identical to domestic mail_trans_tot.',
  });
  assert.equal(
    erratumMatchesPlace(alUocava, { stateAbbr: 'AL', year: 2024, measureKey: 'mail_rejection_rate' }),
    false,
  );
  assert.equal(
    erratumMatchesPlace(alUocava, { stateAbbr: 'AL', year: 2024, measureKey: 'mail_return_rate' }),
    false,
  );

  const wholeRowWithUocavaNote = makeErratum({
    state_abbr: 'IL',
    years: '2016',
    affected_columns: 'mail_*;trans_tot;retrn_*',
    evidence_summary: 'Whole row copied including domestic mail and UOCAVA sections.',
  });
  assert.equal(
    erratumMatchesPlace(wholeRowWithUocavaNote, { stateAbbr: 'IL', year: 2016, measureKey: 'mail_rejection_rate' }),
    true,
  );

  const summaryMentionsTurnout = makeErratum({
    affected_columns: 'mail_ret;mail_rej_tot',
    evidence_summary: 'Mail counts inconsistent even though turnout_tot looks normal.',
  });
  assert.equal(
    erratumMatchesPlace(summaryMentionsTurnout, {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'provisional_rejection_per_1k',
    }),
    false,
  );
});

test('year token and range matching avoids substring false positives and trims places whitespace', () => {
  assert.equal(erratumMatchesPlace(makeErratum({ years: '2020;2024' }), { stateAbbr: 'TX', year: 2020 }), true);
  assert.equal(erratumMatchesPlace(makeErratum({ years: '2020;2024' }), { stateAbbr: 'TX', year: 2024 }), true);
  assert.equal(erratumMatchesPlace(makeErratum({ years: '2020;2024' }), { stateAbbr: 'TX', year: 2022 }), false);
  assert.equal(erratumMatchesPlace(makeErratum({ years: '2016-2024' }), { stateAbbr: 'TX', year: 2020 }), true);
  assert.equal(erratumMatchesPlace(makeErratum({ years: '2016-2024' }), { stateAbbr: 'TX', year: 2014 }), false);
  assert.equal(erratumMatchesPlace(makeErratum({ years: '2016–2024' }), { stateAbbr: 'TX', year: 2020 }), true);
  assert.equal(erratumMatchesPlace(makeErratum({ years: '2016 - 2024' }), { stateAbbr: 'TX', year: 2024 }), true);
  assert.equal(erratumMatchesPlace(makeErratum({ years: '2016 - 2024' }), { stateAbbr: 'TX', year: 2015 }), false);

  assert.throws(
    () => erratumMatchesPlace(makeErratum({}), { stateAbbr: 'TX', year: 2024, measureKey: 'nonexistent_measure' }),
    /Unknown measureKey/,
  );
  assert.throws(
    () => erratumMatchesPlace(makeErratum({}), { stateAbbr: 'TX', year: 2024, measureKey: 'toString' }),
    /Unknown measureKey/,
  );

  assert.equal(
    erratumMatchesPlace(
      makeErratum({ state_abbr: 'CA', scope: 'jurisdiction', places: '607100000', affected_columns: 'prov_rej' }),
      { stateAbbr: 'CA', fips: ' 6071 ', year: 2024, measureKey: 'provisional_rejection_per_1k' },
    ),
    true,
  );
  assert.equal(
    erratumMatchesPlace(
      makeErratum({ state_abbr: 'CA', scope: ' Statewide ', places: '607100000', affected_columns: 'prov_rej' }),
      { stateAbbr: 'CA', fips: '06037', year: 2024, measureKey: 'provisional_rejection_per_1k' },
    ),
    true,
  );

  const spacedPlaces = makeErratum({
    scope: 'jurisdiction',
    places: '4820100000; 4815700000 ',
    affected_columns: 'prov_rej',
  });
  assert.equal(
    erratumMatchesPlace(spacedPlaces, {
      stateAbbr: 'TX',
      fips: '48157',
      year: 2024,
      measureKey: 'provisional_rejection_per_1k',
    }),
    true,
  );

  // Unnamed multi_jurisdiction errata (empty/whitespace places) apply at state level, never to an individual county (M12).
  assert.equal(
    erratumMatchesPlace(makeErratum({ scope: 'multi_jurisdiction', places: '   ', affected_columns: 'prov_rej' }), {
      stateAbbr: 'TX',
      fips: '48157',
      year: 2024,
      measureKey: 'provisional_rejection_per_1k',
    }),
    false,
  );
  assert.equal(
    erratumMatchesPlace(makeErratum({ scope: 'multi_jurisdiction', places: '   ', affected_columns: 'prov_rej' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'provisional_rejection_per_1k',
    }),
    true,
  );

  // Empty affected_columns falls back to evidence_summary cleanly
  assert.equal(
    erratumMatchesPlace(makeErratum({ affected_columns: '', evidence_summary: 'UOCAVA mail_ret discrepancy in county' }), {
      stateAbbr: 'TX',
      year: 2024,
      measureKey: 'mail_rejection_rate',
    }),
    true,
  );
});

test('real upstream_errata.csv rows match expected measures without over-flagging', () => {
  const errata = loadErrata();
  assert.ok(errata.length > 3000, `expected >3000 errata rows, got ${errata.length}`);

  const provRows = errata.filter((r) => /^(?:prov_rej|prov_tot;prov_rej)$/.test((r.affected_columns ?? '').trim()));
  assert.ok(provRows.length >= 20, `expected >=20 prov_rej rows, got ${provRows.length}`);
  for (const row of provRows) {
    assert.equal(
      erratumMatchesPlace(row, { stateAbbr: row.state_abbr!, measureKey: 'provisional_rejection_per_1k' }),
      true,
      row.erratum_id,
    );
  }

  const removRows = errata.filter((r) => /\bremov_(?:tot|novote)\b/.test(r.affected_columns ?? ''));
  assert.ok(removRows.length >= 50, `expected >=50 remov_tot/remov_novote rows, got ${removRows.length}`);
  for (const row of removRows) {
    assert.equal(erratumMatchesPlace(row, { stateAbbr: row.state_abbr!, measureKey: 'purge_rate' }), true, row.erratum_id);
    assert.equal(
      erratumMatchesPlace(row, { stateAbbr: row.state_abbr!, measureKey: 'nonvoting_removal_rate' }),
      true,
      row.erratum_id,
    );
  }

  const mailWildcardRows = errata.filter((r) => (r.affected_columns ?? '').includes('mail_*'));
  assert.ok(mailWildcardRows.length >= 2, `expected >=2 mail_* rows, got ${mailWildcardRows.length}`);
  for (const row of mailWildcardRows) {
    assert.equal(
      erratumMatchesPlace(row, { stateAbbr: row.state_abbr!, measureKey: 'mail_rejection_rate' }),
      true,
      row.erratum_id,
    );
  }

  const mailCureRows = errata.filter((r) => /\bmail_cure_/i.test(r.affected_columns ?? ''));
  assert.ok(mailCureRows.length >= 13, `expected >=13 mail_cure_* rows, got ${mailCureRows.length}`);
  for (const row of mailCureRows) {
    assert.equal(
      erratumMatchesPlace(row, { stateAbbr: row.state_abbr!, measureKey: 'mail_rejection_rate' }),
      true,
      row.erratum_id,
    );
  }

  const turnoutUocavaOnlyRows = errata.filter((r) => (r.affected_columns ?? '').trim() === 'turnout_uocava');
  assert.ok(
    turnoutUocavaOnlyRows.length >= 105,
    `expected >=105 turnout_uocava-only rows, got ${turnoutUocavaOnlyRows.length}`,
  );
  for (const row of turnoutUocavaOnlyRows) {
    assert.equal(
      erratumMatchesPlace(row, { stateAbbr: row.state_abbr!, measureKey: 'uocava_rejection_rate' }),
      true,
      `${row.erratum_id} -> uocava_rejection_rate`,
    );
    assert.equal(
      erratumMatchesPlace(row, { stateAbbr: row.state_abbr!, measureKey: 'uocava_return_rate' }),
      true,
      `${row.erratum_id} -> uocava_return_rate`,
    );
  }

  const fwabRejRows = errata.filter((r) => /\bfwab_rej_/i.test(r.affected_columns ?? ''));
  assert.ok(fwabRejRows.length >= 35, `expected >=35 fwab_rej_* rows, got ${fwabRejRows.length}`);
  for (const row of fwabRejRows) {
    assert.equal(
      erratumMatchesPlace(row, { stateAbbr: row.state_abbr!, measureKey: 'uocava_rejection_rate' }),
      true,
      `${row.erratum_id} -> uocava_rejection_rate`,
    );
    const hasReturnCol = /\b(?:uocava\b|trans_|retrn_|fwab_(?:rec_|count_))/i.test(row.affected_columns ?? '');
    assert.equal(
      erratumMatchesPlace(row, { stateAbbr: row.state_abbr!, measureKey: 'uocava_return_rate' }),
      hasReturnCol,
      `${row.erratum_id} -> uocava_return_rate`,
    );
  }

  const fwabRecOrCountRows = errata.filter((r) => /\bfwab_(?:rec_|count_)/i.test(r.affected_columns ?? ''));
  assert.ok(fwabRecOrCountRows.length >= 60, `expected >=60 fwab_rec/count rows, got ${fwabRecOrCountRows.length}`);
  for (const row of fwabRecOrCountRows) {
    assert.equal(
      erratumMatchesPlace(row, { stateAbbr: row.state_abbr!, measureKey: 'uocava_rejection_rate' }),
      true,
      `${row.erratum_id} -> uocava_rejection_rate`,
    );
    assert.equal(
      erratumMatchesPlace(row, { stateAbbr: row.state_abbr!, measureKey: 'uocava_return_rate' }),
      true,
      `${row.erratum_id} -> uocava_return_rate`,
    );
  }

  const medslRows = errata.filter((r) => (r.affected_columns ?? '').includes('residual_vote_'));
  assert.equal(medslRows.length, 2);
  for (const row of medslRows) {
    assert.equal(
      erratumMatchesPlace(row, { stateAbbr: row.state_abbr!, measureKey: 'no_president_vote_rate' }),
      true,
      row.erratum_id,
    );
  }

  const waitMatches = errata.filter((r) =>
    erratumMatchesPlace(r, { stateAbbr: r.state_abbr!, measureKey: 'wait_minutes' }),
  );
  const disabilityMatches = errata.filter((r) =>
    erratumMatchesPlace(r, { stateAbbr: r.state_abbr!, measureKey: 'disability_turnout_gap' }),
  );
  const pollingPlaceMatches = errata.filter((r) =>
    erratumMatchesPlace(r, { stateAbbr: r.state_abbr!, measureKey: 'voters_per_polling_place' }),
  );

  assert.equal(waitMatches.length, 0);
  assert.equal(disabilityMatches.length, 0);
  assert.ok(
    pollingPlaceMatches.length > 100 && pollingPlaceMatches.length < errata.length / 2,
    `expected 100 < voters_per_polling_place matches < ${errata.length / 2}, got ${pollingPlaceMatches.length}`,
  );

  const byId = new Map(errata.map((r) => [r.erratum_id, r]));
  const assertRow = (id: string, measureKey: string, expected: boolean) => {
    const row = byId.get(id);
    assert.ok(row, `missing real erratum row ${id}`);
    assert.equal(
      erratumMatchesPlace(row, { stateAbbr: row.state_abbr!, measureKey }),
      expected,
      `${id} vs ${measureKey}`,
    );
  };

  assertRow('AL_2024_UOCAVA_MAIL_DUPLICATION', 'mail_rejection_rate', false);
  assertRow('AL_2024_UOCAVA_MAIL_DUPLICATION', 'mail_return_rate', false);
  assertRow('AL_2024_UOCAVA_MAIL_DUPLICATION', 'uocava_rejection_rate', true);
  assertRow('AL_2024_UOCAVA_MAIL_DUPLICATION', 'uocava_return_rate', true);
  assertRow('TX_2012_HARDIN_MAIL_BALLOTS_AS_OVERSEAS', 'mail_return_rate', true);
  assertRow('AZ_2024_MAIL_REJECTED_NOT_VOTES', 'mail_rejection_rate', true);
  assertRow('AZ_2024_MAIL_REJECTED_NOT_VOTES', 'mail_return_rate', false);
  assertRow('CO_2024_DROP_BOX_BALLOTS_TOO_LOW', 'mail_rejection_rate', false);
  assertRow('CO_2024_DROP_BOX_BALLOTS_TOO_LOW', 'mail_return_rate', false);
  assertRow('CO_2024_DROP_BOX_BALLOTS_TOO_LOW', 'dropboxes_per_100k', false);
  assertRow('UT_2022_WASHINGTON_PREREG_ONLY_A3', 'purge_rate', false);
  assertRow('UT_2022_MISSING_REGIST_TOT_INVERSION', 'turnout_rate', false);
  assertRow('UT_2022_MISSING_REGIST_TOT_INVERSION', 'turnout_of_registered', true);
  assertRow('NC_2024_WAKE_EARLY_SITES_COPIED', 'voters_per_polling_place', false);
  assertRow('SD_2024_OVERSEAS_SENT_TOO_HIGH', 'uocava_rejection_rate', false);
  assertRow('SD_2024_OVERSEAS_SENT_TOO_HIGH', 'uocava_return_rate', true);
  assertRow('ID_2016_ZEROS_IN_A_LIST', 'uocava_rejection_rate', true);
  assertRow('ID_2016_ZEROS_IN_A_LIST', 'uocava_return_rate', false);
  assertRow('NJ_2020_WRITE_IN_REASON_NOT_RECORDED', 'uocava_rejection_rate', true);
  assertRow('NJ_2020_WRITE_IN_REASON_NOT_RECORDED', 'uocava_return_rate', false);
  assertRow('AR_2018_NOT_OVERSEAS_VOTERS', 'uocava_rejection_rate', true);
  assertRow('AR_2018_NOT_OVERSEAS_VOTERS', 'uocava_return_rate', true);
  assertRow('CA_2012_NOT_OVERSEAS_VOTERS', 'uocava_rejection_rate', true);
  assertRow('CA_2012_NOT_OVERSEAS_VOTERS', 'uocava_return_rate', true);
  assertRow('FL_2016_NOT_OVERSEAS_VOTERS', 'uocava_rejection_rate', true);
  assertRow('FL_2016_NOT_OVERSEAS_VOTERS', 'uocava_return_rate', true);
  assertRow('NC_2006_MAIL_BALLOTS_AS_OVERSEAS', 'uocava_rejection_rate', true);
  assertRow('NC_2006_MAIL_BALLOTS_AS_OVERSEAS', 'uocava_return_rate', true);
  assertRow('AL_2006_BALLOTS_DO_NOT_FIT', 'uocava_rejection_rate', false);
  assertRow('AL_2006_BALLOTS_DO_NOT_FIT', 'uocava_return_rate', false);
  assertRow('CO_2024_DROP_BOX_BALLOTS_TOO_LOW', 'uocava_rejection_rate', false);
  assertRow('CO_2024_DROP_BOX_BALLOTS_TOO_LOW', 'uocava_return_rate', false);

  // Synthetic controls for FWAB receipt/count prefixes and mixed turnout_uocava exclusions
  for (const col of ['fwab_rec_tot', 'fwab_count_tot']) {
    assert.equal(
      erratumMatchesPlace(makeErratum({ affected_columns: col }), {
        stateAbbr: 'TX',
        year: 2024,
        measureKey: 'uocava_rejection_rate',
      }),
      true,
      `${col} -> uocava_rejection_rate`,
    );
    assert.equal(
      erratumMatchesPlace(makeErratum({ affected_columns: col }), {
        stateAbbr: 'TX',
        year: 2024,
        measureKey: 'uocava_return_rate',
      }),
      true,
      `${col} -> uocava_return_rate`,
    );
  }
  for (const mixedCols of ['turnout_uocava;turnout_mail', 'turnout_uocava;turnout_*', 'turnout_uocava;turnout_allmail']) {
    for (const measureKey of ['uocava_return_rate', 'uocava_rejection_rate'] as const) {
      assert.equal(
        erratumMatchesPlace(makeErratum({ affected_columns: mixedCols }), {
          stateAbbr: 'TX',
          year: 2024,
          measureKey,
        }),
        false,
        `${mixedCols} must not match ${measureKey}`,
      );
    }
  }
});

test('isDataError excludes filled_in pre-fills while keeping data errors and answers_lost intact', () => {
  assert.equal(analyticsIsDataError, isDataError);
  assert.equal(isDataError({ marks: 'filled_in' }), false);
  assert.equal(isDataError({ marks: ' FILLED_IN ' }), false);
  assert.equal(isDataError({ marks: 'error;filled_in' }), false);
  assert.equal(isDataError({ marks: 'error' }), true);
  assert.equal(isDataError({ marks: 'answers_lost' }), true);
  assert.equal(isDataError({ marks: 'pollworkers;pollworker_minimum' }), true);
  assert.equal(isDataError({ marks: 'blanks_in_other' }), true);
  assert.equal(isDataError({ marks: '' }), true);
  assert.equal(isDataError({}), true);

  const errata = loadErrata();
  const byId = new Map(errata.map((r) => [r.erratum_id, r]));
  for (const id of ['HI_2024_KALAWAO_FILLED_IN', 'ME_2024_OVERSEAS_FILLED_IN', 'ME_2024_OVERSEAS_OFFICE_FILLED_IN']) {
    const row = byId.get(id);
    assert.ok(row, `missing real erratum row ${id}`);
    assert.equal(isDataError(row), false, `${id} must not be treated as a data error`);
  }
  assert.equal(isDataError(byId.get('KS_2020_OVERSEAS_ANSWERS_LOST')!), true);
  assert.equal(isDataError(byId.get('AL_2024_UOCAVA_MAIL_DUPLICATION')!), true);
});

test('filled_in entries stay visible in KnownErrors without tripping press-kit or reporting error counts', () => {
  const meFilledIn = makeErratum({
    erratum_id: 'ME_2024_OVERSEAS_FILLED_IN',
    state_abbr: 'ME',
    years: '2024',
    scope: 'statewide',
    places: '',
    affected_columns: 'count_*;fpca_*;fwab_*;rej_*;retrn_*;trans_*;uocv_*',
    marks: 'filled_in',
    basis: 'contradiction',
    evidence_summary: 'The state counts the ballots of military and overseas voters for all of Maine.',
    source_reference: '2024 EAVS report, Table 6 on page 270',
  });
  const txRealError = makeErratum({
    erratum_id: 'TX_2024_REAL_ERROR',
    state_abbr: 'TX',
    years: '2024',
    scope: 'statewide',
    places: '',
    affected_columns: 'mail_ret;mail_rej_tot',
    marks: 'error;mail',
    basis: 'contradiction',
    evidence_summary: 'Synthetic real data error.',
    source_reference: 'EAVS_Time_Series_2004_2024.xlsx (v2.0)',
  });

  // KnownErrors still surfaces filled_in notes with their marks preserved.
  const stateKnown = errorsOfState([meFilledIn]);
  assert.equal(stateKnown.length, 1);
  assert.equal(stateKnown[0]!.marks, 'filled_in');
  const countyKnown = errorsOfCounty([meFilledIn], {
    stateAbbr: 'ME',
    fips: '23005',
    year: 2024,
    heldBack: null,
  });
  assert.equal(countyKnown.length, 1);
  assert.equal(countyKnown[0]!.marks, 'filled_in');

  // County Press Kit does NOT stamp "Reporting error" for filled_in entries, while still flagging real errors.
  const packet = buildCountyPressKit({
    countyFips: '23005',
    countyName: 'Cumberland County',
    stateAbbr: 'ME',
    stateName: 'Maine',
    year: 2024,
    peerGroupLabel: 'large county areas',
    peerCount: 40,
    measures: [
      {
        key: 'reporting_score',
        label: 'Reporting score',
        unit: 'score',
        value: 0.92,
        formattedValue: '92%',
        numerator: 92,
        denominator: 100,
        peerMedian: 0.9,
        formattedPeerMedian: '90%',
        statusLabel: 'Typical',
        source: 'EAC EAVS 2024',
      },
    ],
    errata: countyKnown,
    wordingLimitations: [],
    datasetAlias: 'transparency-scorecard-jurisdiction',
    datasetSha256: 'a'.repeat(64),
  });
  assert.equal(packet.measures[0]!.filingStatus, 'No notice');
  assert.equal(packet.measures[0]!.publishableAsFact, true);

  // reporting.ts buildMissingFinding does NOT count filled_in-only states in withErrata.
  const store = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'ME', state_full: 'Maine', state_fips: '23', is_territory: false },
      { State_Abbr: 'HI', state_full: 'Hawaii', state_fips: '15', is_territory: false },
      { State_Abbr: 'TX', state_full: 'Texas', state_fips: '48', is_territory: false },
    ],
    dimCounties: [],
    scoreState: [
      { Year: 2024, State_Abbr: 'ME', reported_of_applicable_share: 0.72 },
      { Year: 2024, State_Abbr: 'HI', reported_of_applicable_share: 0.95 },
      { Year: 2024, State_Abbr: 'TX', reported_of_applicable_share: 0.94 },
    ],
    errataRows: [
      meFilledIn,
      makeErratum({
        erratum_id: 'HI_2024_KALAWAO_FILLED_IN',
        state_abbr: 'HI',
        years: '2024',
        scope: 'jurisdiction',
        places: '1500500000',
        affected_columns: '*',
        marks: 'filled_in',
      }),
      txRealError,
    ],
    ericTimeline: [],
  });
  const finding = buildMissingFinding(store)!;
  const knownErrorsNote = finding.context.find((c) => c.id === 'known-errors')!;
  assert.equal(
    knownErrorsNote.plainSummary,
    '0 of these 1 states also have an error on our list for 2024, and so do 1 of the 2 others.',
  );
});

test('whyMissing(not_available) does not blame the place for form-filled-in answers', () => {
  const missing = whyMissing('not_available', 'uocava_rejection_rate', 2024, 'Maine');
  assert.equal(missing.label, 'Not available');
  assert.equal(
    missing.sentence,
    'The 2024 federal survey has “not available” here for Maine. That is not the same as zero.',
  );
  assert.doesNotMatch(missing.sentence, /marked this as not available/i);
});
