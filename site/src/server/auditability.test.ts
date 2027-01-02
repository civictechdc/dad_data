import assert from 'node:assert/strict';
import test from 'node:test';
import { gunzipSync } from 'node:zlib';
import { parquetMetadata, parquetReadObjects, parquetSchema } from 'hyparquet';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { AuditabilityBackdrop } from '../client/components/AuditabilityBackdrop.js';
import { auditabilityFor, auditabilityForFinding, indexAuditability, MART5_COLUMNS, MART5_OPTIONAL_COLUMNS } from './auditability.js';
import { buildDreAuditSummary } from './core-store.js';
import { buildCoreStoreFromTables } from './data-service.js';
import { isPaperlessForAll, paperlessAuditCsv } from './paperless.js';
import { paperInState, readVotingMethods } from './voting-methods.js';
import { validateParquetColumns } from './ddk-client.js';
import type { AuditabilityDetails, FindingCardSummary } from './types.js';

// PyArrow test fixtures. Both rows are Colorado 2024 with a combined difference of 12.
// The second adds the six future fields, including a zero ballot-count difference.
const LEGACY = 'H4sIAAAAAAACE81Wu27UQBSddRxnE6VYhYwToxUsRSyQSBRQEA1FItIgRSKCCglpNLYnxMixzYzX4QNSUvAJFBQpKSkoKPiMlBQU' +
  'KVOm4NqzjL27fkSEgtW+NPecc+/cl7y/8+IBNvAyXn6NNYzyj47RUh8hpHV+zaH8BYge7lUhNPh++hzsOtYzuzZuR/+FpRS7MRG7' +
  '1rmm/W9jqsm4hlTGaxDdVsRigfiHkXVa/aJWxAyq6qeKnOvW5cojtGoI95AdUXwfRNa0Vf0VoxzhRfi78DKhCSM7jsPX0F7GxRoc' +
  'rzCaCvJ2yH3h+W7iRyFxo2GYBN/+IAY5IqYx4wETgnicjeFFAb1VAU2jhHEiDilnBXA5B7LYqTbjNG0MyQT7uJcSAAGgB4BDKggd' +
  'en5CAnosjxdGxzyg8uAGHEiML4jjh54fvilc0CAgDnxFyUiJeUUMS4p6RP2QJOz9yH+W95siTzb4gcjChIlCQQLsAuDQBGomSMRJ' +
  'zJnrh+4kuF+AkyihAaGOICnlPg1dJqPpFRARDblbSuZqduPCLGP2KOiocG8LP0ihDNHBge/6mYMcFHsHMrESdWcS5dIwpVCACZw9' +
  'hUt5RTllBVby6KYJyNSsvnVp2qgPvb1mIEs2MwaDuWvu2t1nfZgFuCJ6cs+wbJTNQQZelOBSu+eUbXPb3isopm6VSZok1Q1DrrBl' +
  'btkfOuNe8+VTEmidFaX0vUWpZZSUzkWLTuWkKfap1syuHkRFP2uh18yp4n+cqeEjCxvW9BSrSv6QRGOq+pJYmnNFOdEbKVWboHBX' +
  'xy3ds2JZqHuezDbnqWKXKO7XOu5oKhpWjZqV89maYRlpXHEbKb0vRrNe48JSKhd1KqOsTO20IidzzfmsXXlK4XyuOattG1Fd4lO3' +
  'ORXtS1NJ/ey2VelKe1Xpnc7X6MmOr9u8quvP5yu63vy8YGp2F37Q3UFM+bshS9bdOF6nnEfHAxATEMng4eONzY1N2N/woHHNNzqD' +
  'B7h9eOr+DYY6CU56CwAA';
const SPLIT = 'H4sIAAAAAAACE81XMW/TQBS+uG6apqkUldqtUQpBqBYMrQoqgoGhEV2QKlGVCQnJutiX1lVih7PjwsbQkYGfwNiBgYGBoQMDAz+C' +
  'kYGhA0MHhg4828nZSe7sAB2IEie6+77v3n3v7j1lt7F3Rykqi8ric0VSUPSRFbRQQwhJhR8zKHoBoqpUeQgJno+ewLysyOG8NDyP' +
  '/ouZVOzFkdilwj/O/21MAsclxBwXIEq5iEqCuMTICrnrolzEFOKdJ67nAoWvf7J7AUKGZ2Nvp3FJOxEgZgcIWbtYuYeWi555QDpY' +
  'eQAjq9Ky/IxgipQK/Cw/9bFPjEazSVfRTshWJBheIjjwjMMetT3LNn3bdQzT7Tl++3SAqEeILu4S2iaeZ1iUDOG9BHqNAw1cn1DD' +
  'O8CUJMDFCEi6Tf60EgSZIakwP7xKCoAAUAXAAfYM3LNs32jjo3i43B+mbRwPXIGBGGN7RtN2LNvZT5bA7bbRhIfr95WIlcSwwKgd' +
  'bDuGT1721w99v+pFZsM6EJnjEy9RiAF6AmhiH3LmGS41upSYtmOOgmsJ2Hd93DZw0zMCTG3smCSOpppAPLdHzZSZy+GOk+k4ZguD' +
  'Dgv3ume3A0iD22rZph0uEIG6Vis2NkbdGEWZ2AkwJGAEp4/hAspJZ5yBpSi6cULfxzBhHTgmPHoIuAmAnmMD2wNes2NxkZXxfJmu' +
  'RQb3ILaAOdTBjt2ClI3YPJoJOBivOJCVtBDdh6WGMKqk1bSLmo5qcGVXi0iL76gCE+q2uq2XHtfggkPm0MPbRU1HYakKwZUYnLrF' +
  'EWVL3dJ3Eooqa2mSFJNEdzxS2FQ39TeF4VWj/pASyC0BTOlzjlJOhWA65zk63ALC2CdSNptfXxj9Ww5dUH4Y/+2UgI80paiNFyeW' +
  'yS8xsTiW/ZiYKl+McixnUngFLllOxE3tk1MD2T6Pp7N94pRIxv0k4vZvRUYFZXflbFpwWfoaExZZpvehmK2XWYeZyrlIpe/KWKlO' +
  'PJnJ9lNYyZnC2Uy2q3mFnm3iXSnbivxewKS+l/KyNFG7YHonswK9+MSLGgo79WezglM/OHninsNieF/O3tMkbYmJ/Sxn13xO52Lc' +
  'j3Op4l/SOKHkNTYm9Wtu8tM/1vuYymklWyW7PTKZ1/McGfV0XpX0EnyhW/Uupi96xF8zu901TKl7VA/dBnfrd++vb6xvQJOF5n7p' +
  'b3Q4h9Au/J/9DaosKmXUDgAA';

async function martRows(fixture: string, omit: string[] = []) {
  const buffer = Uint8Array.from(gunzipSync(Buffer.from(fixture, 'base64'))).buffer;
  const metadata = parquetMetadata(buffer);
  const schema = parquetSchema(metadata).children.map((c) => c.element.name);
  const columns = validateParquetColumns(
    'mart-5-tech-audits-certification', schema.filter((name) => !omit.includes(name)),
    [...MART5_COLUMNS, ...MART5_OPTIONAL_COLUMNS], { optionalColumns: [...MART5_OPTIONAL_COLUMNS] },
  );
  return parquetReadObjects({ file: buffer, metadata, columns });
}

function render(data?: AuditabilityDetails, multiplePlaces?: number) {
  const html = renderToStaticMarkup(React.createElement(MemoryRouter, null,
    React.createElement(AuditabilityBackdrop, { data, year: 2024, multiplePlaces })));
  return html.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim();
}

const FORBIDDEN = /\b(HMPB|BMD|DRE|RLA|CVR|EAVS|E[1-5])\b/;
const assertPlain = (text: string) => assert.doesNotMatch(text, FORBIDDEN);

test('both mart schemas render actual results and preserve required-column checks', async () => {
  await assert.rejects(() => martRows(LEGACY, ['Year']), /missing required column\(s\): Year/);
  const site = (mart5: Awaited<ReturnType<typeof martRows>>) =>
    render(auditabilityFor(buildCoreStoreFromTables({ mart5 }), 2024, 'CO'));
  const legacy = site(await martRows(LEGACY, ['silver_official_audit_pdf_count', 'silver_official_canvass_pdf_count',
    'silver_official_cvr_jurisdiction_count', 'has_silver_official_cvr']));
  assert.match(legacy, /All differences added up: 12/);
  assert.match(legacy, /Are there records of each ballot\? Not in our tables\./);
  assert.doesNotMatch(legacy, /ballots listed|counted differently|winning margin|in our archive/);
  assertPlain(legacy);

  const splitDetails = auditabilityFor(buildCoreStoreFromTables({ mart5: await martRows(SPLIT) }), 2024, 'CO');
  const split = render(splitDetails);
  assert.match(split, /Is there paper to check\? Not in our tables\. Do state rules/);
  assert.match(split, /Yes, a risk-limiting audit\. [^.]+\. What did/, 'a no can mean that the rules do not say, so it is not repeated');
  assert.equal(split.match(/Difference between the ballots listed and the ballots recorded: 0/g)?.length, 1);
  assert.match(split, /Votes that people and machines counted differently: 3/);
  assert.match(split, /Votes by which the winning margin changed: 9/);
  assert.match(split, /Official reports of checks in our archive: 1/);
  assert.doesNotMatch(split, /in our archive: 0/, 'none in our archive does not mean that nobody checked');
  assert.match(split, /without names, for 3 places in this state/);
  assert.doesNotMatch(split, /All differences added up/);
  assertPlain(split);
  for (const word of ['BMD', 'RLA', 'CVR', 'E3']) {
    const planted = render({ ...splitDetails, marking: ['First method', word, 'Last method'] });
    assert.throws(() => assertPlain(planted), { name: 'AssertionError' }, word);
  }
});

test('county equipment preserves flags, marking methods and mail delivery on matched survey rows', () => {
  const place = { Year: 2024, State_Abbr: 'CO' };
  const inventory = (fips_10_digit: string, verifier_ed_marking_method: string, verifier_all_mail_ballot = false) =>
    ({ State_Abbr: 'CO', fips_10_digit, verifier_ed_marking_method, verifier_all_mail_ballot });
  const mixed = { ...inventory('0800200000', 'Hand marked paper ballots and BMDs'), verifier_has_paperless_dre: true };
  const store = buildCoreStoreFromTables({
    timeseries: [
      { ...place, eavs_row_id: 'exact-one', FIPSCode: '0800100000', county_fips: '08001' },
      { ...place, eavs_row_id: 'exact-two', FIPSCode: '0800300000', county_fips: '08003' },
    ],
    vvInventory: [
      mixed, mixed, inventory('0800300000', 'Hand marked paper ballots and BMDs', true),
      inventory('0800100000', 'DREs without VVPAT for all voters'),
    ],
    auditabilityInputs: {
      crosswalk: [
        { ...place, fips_10_digit: '0800200000', eavs_row_id: 'exact-one' },
        { ...place, fips_10_digit: '0800300000', eavs_row_id: 'exact-two' },
      ],
      coverage: [],
    },
    mart5: [{ ...place, vv_audit_main_code: 'APEA', has_silver_official_cvr: true }],
  });

  const first = render(auditabilityFor(store, 2024, 'CO', '08001'));
  assert.match(first, /Is there paper to check\? For most votes\. Voters with a disability can use a machine that keeps no paper record\. Paper ballots that voters fill in by hand Machines that mark a paper ballot for the voter Machines for voters with a disability that keep no paper record Do/);
  assert.match(first, /In the whole state Yes, a check of some of the ballots\. What/);
  assert.match(first, /Not in our tables\. That doesn’t mean that nobody checked\. Are there records of each ballot\? Not in our tables\./);
  assertPlain(first);

  const second = render(auditabilityFor(store, 2024, 'CO', '08003'));
  assert.match(second, /Yes\. Verified Voting, a nonprofit, lists no voting machines without a paper record here\. .* A mail ballot for every voter Do/);
  assert.match(render(auditabilityFor(store, 2024, 'CO')), /In 1 of 3 election offices, the voting machines keep no paper record\. In 1 more, only the machine for voters with a disability keeps none\. .* keep no paper record: 1 of 3 offices/);
  assert.match(render(auditabilityFor(store, 2022, 'CO', '08003')), /Is there paper to check\? Not in our tables\./);

  const finding = { year: 2024, stateAbbr: 'CO', statesNamed: ['CO', 'UT'], countyFips: null } as FindingCardSummary;
  assert.equal(auditabilityForFinding(store, finding), undefined);
  const multi = render(undefined, 2);
  assert.match(multi, /This finding covers 2 states/);
  assert.equal(multi.match(/See each state’s page\./g)?.length, 4);
  assert.doesNotMatch(multi, /Not in our tables/);
});

test('each ineligible archive row says nothing about county ballot records', () => {
  const county = { Year: 2024, State_Abbr: 'CO', election_type: 'general', geo_grain: 'county', county_fips_2022: '08001', has_official_cvr: true };
  const store = buildCoreStoreFromTables({ mart5: [{ ...county, has_silver_official_cvr: true }] });
  const onPage = (row: Record<string, unknown>) => {
    const auditability = indexAuditability(store, { crosswalk: [], coverage: [row] });
    return auditabilityFor({ ...store, auditability }, 2024, 'CO', '08001').records;
  };
  const ineligible = {
    'statewide record': { geo_grain: 'state' },
    'wrong year': { Year: 2022 },
    'wrong state': { State_Abbr: 'AK' },
    'primary record': { election_type: 'primary' },
    'mirror only': { has_official_cvr: false, has_mirror_cvr: true },
  };
  for (const [name, change] of Object.entries(ineligible)) {
    assert.match(onPage({ ...county, ...change }), /^Not in our tables\.$/, name);
  }
  assert.match(onPage(county), /^Yes\. .* for this county\./);
});

test('universal ballot-marking machine jurisdictions stay distinct from accessible-option BMDs', () => {
  const place = { Year: 2024, State_Abbr: 'TX' };
  const store = buildCoreStoreFromTables({
    vvInventory: [
      { State_Abbr: 'TX', fips_10_digit: '4800100000', verifier_ed_marking_method: 'Ballot Marking Devices for all voters' },
      { State_Abbr: 'TX', fips_10_digit: '4800300000', verifier_ed_marking_method: 'Hand marked paper ballots and BMDs' },
    ],
    mart5: [{ ...place }],
  });
  const text = render(auditabilityFor(store, 2024, 'TX'));
  assert.match(text, /Paper ballots that voters fill in by hand: 1 of 2 offices/);
  assert.match(text, /Machines that mark a paper ballot for the voter: 2 of 2 offices/);
  assert.match(text, /Machines that mark a paper ballot, for all voters: 1 of 2 offices/);
  assertPlain(text);
});

test('Texas county with both universal BMD label and standalone paperless DRE never renders contradictory "for all voters" (V5-11c-M1)', () => {
  const place = { Year: 2024, State_Abbr: 'TX' };
  const store = buildCoreStoreFromTables({
    timeseries: [
      { ...place, eavs_row_id: 'tx-fort-bend', FIPSCode: '4815700000', county_fips: '48157' },
      { ...place, eavs_row_id: 'tx-travis', FIPSCode: '4845300000', county_fips: '48453' },
    ],
    vvInventory: [
      {
        State_Abbr: 'TX',
        fips_10_digit: '4815700000',
        verifier_ed_marking_method: 'Ballot Marking Devices for all voters',
        verifier_has_paperless_dre: true,
      },
      {
        State_Abbr: 'TX',
        fips_10_digit: '4845300000',
        verifier_ed_marking_method: 'Ballot Marking Devices for all voters',
        verifier_has_paperless_dre: false,
      },
    ],
    auditabilityInputs: {
      crosswalk: [
        { ...place, fips_10_digit: '4815700000', eavs_row_id: 'tx-fort-bend' },
        { ...place, fips_10_digit: '4845300000', eavs_row_id: 'tx-travis' },
      ],
      coverage: [],
    },
    mart5: [{ ...place }],
  });

  const fortBend = render(auditabilityFor(store, 2024, 'TX', '48157'));
  // Verified Voting: Fort Bend's touch screens without paper were "used for curbside voting", next to machines that print a ballot.
  assert.match(fortBend, /For most votes\. Voters with a disability can use a machine that keeps no paper record\./);
  assert.match(fortBend, /Machines that mark a paper ballot for the voter/);
  assert.match(fortBend, /Machines for voters with a disability that keep no paper record/);
  assert.doesNotMatch(fortBend, /Touch-screen machines that keep no paper record/);
  assert.doesNotMatch(fortBend, /for all voters/);
  assertPlain(fortBend);

  const travis = render(auditabilityFor(store, 2024, 'TX', '48453'));
  assert.match(travis, /Yes\. Verified Voting, a nonprofit, lists no voting machines without a paper record here\./);
  assert.match(travis, /Machines that mark a paper ballot, for all voters/);
  assertPlain(travis);
});

test('a machine without paper that is there for voters with a disability is told apart from those that everyone uses', () => {
  const paper = (...methods: string[]) =>
    auditabilityFor(buildCoreStoreFromTables({
      vvInventory: methods.map((m, i) => ({ State_Abbr: 'OK', fips_10_digit: `40${i}`, verifier_ed_marking_method: m, verifier_has_paperless_dre: /without VVPAT/.test(m) })),
    }), 2024, 'OK').paper;
  const scanner = 'Hand marked paper ballots; Direct recording assistive interface without VVPAT for accessibility';
  const everyone = 'DREs without VVPAT for all voters';
  const nextToPaper = 'Hand marked paper ballots and DREs without VVPAT';
  assert.equal(paper(scanner), 'For most votes. Voters with a disability can use a machine that keeps no paper record.');
  assert.equal(paper(scanner, scanner), 'For most votes. In all 2 election offices, voters with a disability can use a machine that keeps no paper record.');
  assert.equal(paper(everyone), 'Not for every vote. The voting machines here keep no paper record.');
  assert.equal(paper(nextToPaper), 'For most votes. Voters with a disability can use a machine that keeps no paper record.');
  assert.equal(paper(scanner, everyone, nextToPaper), 'Not for every vote. In 1 of 3 election offices, the voting machines keep no paper record. In 2 more, only the machine for voters with a disability keeps none.');
  assert.equal(paper(''), 'Not recorded for this office.');

  // Blank marking method with verifier_has_paperless_dre=true must never fabricate "For most votes".
  const blankFlagDetails = auditabilityFor(buildCoreStoreFromTables({
    vvInventory: [
      { State_Abbr: 'OK', fips_10_digit: '4000100000', verifier_ed_marking_method: '', verifier_has_paperless_dre: true },
      { State_Abbr: 'OK', fips_10_digit: '4000300000', verifier_ed_marking_method: null, verifier_has_paperless_dre: true },
    ],
  }), 2024, 'OK');
  assert.equal(blankFlagDetails.paper, 'Not for every vote. In all 2 election offices, the voting machines keep no paper record.');
  assert.doesNotMatch(blankFlagDetails.paper, /For most votes/);
  assert.ok(blankFlagDetails.marking.some((m) => m.startsWith('Touch-screen machines that keep no paper record')));
  assert.ok(!blankFlagDetails.marking.some((m) => m.includes('voters with a disability')));
});

test('buildDreAuditSummary ignores blank FIPS/marking rows, matches case-insensitively, and pattern finding deduplicates mixed-type states', () => {
  assert.equal(isPaperlessForAll({ verifier_ed_marking_method: 'dres without  vvpat for all voters' }), true);
  assert.equal(isPaperlessForAll({ verifier_ed_marking_method: 'Hand marked paper ballots and DREs without VVPAT' }), false);

  const dimStates = [
    { State_Abbr: 'LA', state_full: 'Louisiana', state_fips: '22', is_territory: false },
    { State_Abbr: 'TX', state_full: 'Texas', state_fips: '48', is_territory: false },
  ];
  const store = buildCoreStoreFromTables({
    dimStates,
    mart4: [
      { Year: 2020, State_Abbr: 'TX', county_fips_2022: '48001' },
      { Year: 2024, State_Abbr: 'TX', county_fips_2022: '48001' },
    ],
    mart5: [
      { Year: 2020, State_Abbr: 'TX', eavs_jurisdiction_count: 254, eavs_paperless_dre_jurisdictions: 40 },
      { Year: 2024, State_Abbr: 'TX', eavs_jurisdiction_count: 254, eavs_paperless_dre_jurisdictions: 14 },
      { Year: 2020, State_Abbr: 'LA', eavs_jurisdiction_count: 64, eavs_paperless_dre_jurisdictions: 64 },
      { Year: 2024, State_Abbr: 'LA', eavs_jurisdiction_count: 64, eavs_paperless_dre_jurisdictions: 64 },
    ],
    vvDreAudit: [
      // LA has only blank-method/blank-FIPS inventory rows -> must fall back to standalone (64), NOT 0.
      { Year: 2024, State_Abbr: 'LA', verifier_standalone_paperless_dre_count: 64, verifier_hybrid_paperless_dre_count: 0, comparable_jurisdictions: 64, overall_agreement_rate: 1 },
      // TX has both standalone-accessible (4 - 1 = 3) and hybrid (2) -> merged to 5 once in finding context.
      { Year: 2024, State_Abbr: 'TX', verifier_standalone_paperless_dre_count: 4, verifier_hybrid_paperless_dre_count: 2, comparable_jurisdictions: 254, overall_agreement_rate: 1 },
    ],
    vvInventory: [
      { State_Abbr: 'LA', fips_10_digit: '2200100000', verifier_ed_marking_method: '' },
      { State_Abbr: 'LA', fips_10_digit: '', verifier_ed_marking_method: 'DREs without VVPAT for all voters' },
      { State_Abbr: 'TX', fips_10_digit: '4800100000', verifier_ed_marking_method: 'dres without  vvpat for all voters' },
      // Blank FIPS must not count '' as a second TX forAll office; blank method must be ignored.
      { State_Abbr: 'TX', fips_10_digit: '', verifier_ed_marking_method: 'DREs without VVPAT for all voters' },
      { State_Abbr: 'TX', fips_10_digit: '4800300000', verifier_ed_marking_method: '' },
    ],
  });
  const dre = buildDreAuditSummary(store);
  assert.equal(dre.allRows.find((r) => r.stateAbbr === 'LA')?.forAllVoters, 64);
  assert.equal(dre.allRows.find((r) => r.stateAbbr === 'TX')?.forAllVoters, 1);

  const csvLines = paperlessAuditCsv(dre).trim().split(/\r?\n/);
  const csvHeaders = csvLines[0]!.split(',');
  assert.equal(csvHeaders.length, 13);
  assert.equal(csvHeaders[10], 'discrepancy_count');
  assert.equal(csvHeaders[12], 'verifier_paperless_for_all_voters');
  const csvRowFor = (abbr: string) => csvLines.slice(1).map((line) => line.split(',')).find((cols) => cols[0] === abbr);
  assert.equal(csvRowFor('LA')?.[12], '64');
  assert.equal(csvRowFor('TX')?.[12], '1');

  const finding = store.findingsById.get('pattern-paperless-dre-audit-2024');
  assert.ok(finding);
  assert.match(finding.seriesDescription ?? '', /at least one machine without paper/);
  const trendNote = finding.context.find((c) => c.id === 'trend');
  assert.match(trendNote?.plainSummary ?? '', /at least one machine without paper/);
  const hybridNote = finding.context.find((c) => c.id === 'hybrid');
  assert.ok(hybridNote);
  assert.equal(hybridNote.plainSummary.match(/Texas/g)?.length, 1, 'Texas must appear only once when it has both standalone-accessible and hybrid offices');
  assert.match(hybridNote.plainSummary, /5 other election offices in Texas/);
});

test('a state page for an earlier election says what Verified Voting lists for the state then, lever machines included', () => {
  const on = (voting_method: string, offices: number, offices_some_without_paper = 0, leaves_paper: boolean | null = true) =>
    ({ Year: 2008, State_Abbr: 'NY', voting_method, leaves_paper, offices, offices_some_without_paper, registered_voters: 1000 });
  const answer = (...methods: Array<Record<string, unknown>>) =>
    auditabilityFor(buildCoreStoreFromTables({ auditabilityInputs: { methods } }), 2008, 'NY');
  const levers = answer(on('Lever machine', 62, 0, false));
  assert.equal(levers.paper, 'Not for every vote. In all 62 election offices, voting in person left no paper record.');
  assert.deepEqual(levers.marking, ['Lever machine: 62 of 62 offices']);
  const mixed = answer(on('Lever machine', 2, 0, false), on('Paper ballot marked by hand', 10, 3));
  assert.equal(mixed.paper, 'Not for every vote. In 2 of 12 election offices, voting in person left no paper record. In 3 more, some voters could use a machine without one.');
  assert.deepEqual(mixed.marking, ['Paper ballot marked by hand: 10 of 12 offices', 'Lever machine: 2 of 12 offices']);
  assert.equal(answer(on('Paper ballot marked by hand', 77, 77)).paper, 'For most votes. In all 77 election offices, some voters could use a machine that kept no paper record.');
  assert.equal(answer(on('Paper ballot marked by hand', 4), on('Not recorded', 1, 0, null)).paper, 'Not recorded for 1 of 5 election offices.');
  assert.equal(answer(on('Paper ballot marked by hand', 5)).paper, 'Yes. Verified Voting, a nonprofit, lists no voting machines without a paper record here.');
  assert.deepEqual(answer(on('Lever machine', 1, 0, false)), { ...levers, paper: 'Not for every vote. Here, voting in person left no paper record.', marking: ['Lever machine'] });
  assert.deepEqual([answer().paper, answer().marking], ['Not in our tables.', []]);
  const emptyLead = render({ paper: '', marking: ['Lever machine: 20 of 20 offices'], law: 'Not in our tables.', results: [], countyResults: [], records: 'Not in our tables.', county: false, voteCountDifference: null });
  assert.match(emptyLead, /Is there paper to check\? Not in our tables\. Lever machine: 20 of 20 offices/);

  // Lowercase state_abbr is normalized; malformed/zero-office rows are skipped; empty input returns "Not in our tables.".
  const normalized = readVotingMethods([
    { Year: 2008, State_Abbr: 'ny', voting_method: 'Lever machine', leaves_paper: false, offices: 62, offices_some_without_paper: 5, registered_voters: 1000 },
    { Year: 0, State_Abbr: 'ny', voting_method: 'Lever machine', leaves_paper: false, offices: 10, offices_some_without_paper: 0, registered_voters: 100 },
    { Year: 2008, State_Abbr: '', voting_method: 'Lever machine', leaves_paper: false, offices: 10, offices_some_without_paper: 0, registered_voters: 100 },
    { Year: 2008, State_Abbr: 'ny', voting_method: 'Paper ballot marked by hand', leaves_paper: true, offices: 0, offices_some_without_paper: 0, registered_voters: 100 },
  ]);
  assert.equal(normalized.size, 1);
  assert.ok(normalized.has('2008:NY'));
  // Lever rows with a stray offices_some_without_paper count must never be double-counted as "In N more".
  const leverFromLower = paperInState(normalized.get('2008:NY')!);
  assert.equal(leverFromLower.paper, 'Not for every vote. In all 62 election offices, voting in person left no paper record.');
  assert.doesNotMatch(leverFromLower.paper, /more/);
  assert.deepEqual(paperInState([]), { paper: 'Not in our tables.', marking: [] });

  // "Not recorded" (leavesPaper: null) alongside someWithout > 0 must never fabricate "For most votes".
  const unrecordedWithSome = answer(on('Not recorded', 5, 2, null));
  assert.equal(unrecordedWithSome.paper, 'Not recorded for 5 of 5 election offices.');
  assert.doesNotMatch(unrecordedWithSome.paper, /For most votes/);
});

test('what the law says follows the kind of check, whether it is required, and whether it can change the result', () => {
  const law = (mart5: Record<string, unknown>, required?: boolean) => {
    const place = { Year: 2024, State_Abbr: 'TX' };
    return auditabilityFor(buildCoreStoreFromTables({ mart5: [{ ...place, ...mart5 }], lawPanel: [{ ...place, vv_audit_statute_required_flag: required }] }), 2024, 'TX').law;
  };
  assert.match(law({ vv_audit_main_code: 'AODP' }, true), /^Yes, but the check covers only some places, or officials choose how it is done\.$/);
  assert.match(law({ vv_audit_main_code: 'AODP' }, false), /^Not after every election\. /);
  assert.match(law({ vv_audit_main_code: 'AODP' }), /^Optional or partial: the check may happen only if asked, cover only some places, or leave how it is done to officials\.$/);
  const aodp2022 = auditabilityFor(buildCoreStoreFromTables({
    mart5: [{ Year: 2022, State_Abbr: 'IN', vv_audit_main_code: 'AODP' }],
  }), 2022, 'IN').law;
  assert.match(aodp2022, /^Optional or partial: /);
  assert.doesNotMatch(aodp2022, /Only in part:/);
  assert.match(law({ vv_audit_main_code: 'ANON', vv_audit_binding_text: 'No Post-Election Audit Law' }), /^No\. [^.]+\.$/);
  const check = { vv_audit_main_code: 'APEA', vv_audit_is_binding: false };
  assert.equal(law(check), 'Yes, a check of some of the ballots.');
  assert.match(law({ ...check, vv_audit_binding_text: 'No Guidance' }), /The rules don't say whether it can change the result\.$/);
  assert.match(law({ ...check, vv_audit_binding_text: 'Binding on Totals, Not Outcomes' }), /can correct the vote counts, but not change who won\.$/);
  assert.match(law({ ...check, vv_audit_is_binding: true }), /It can change the official result\.$/);
});
