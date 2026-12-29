import assert from 'node:assert/strict';
import test from 'node:test';
import { gunzipSync } from 'node:zlib';
import { parquetMetadata, parquetReadObjects, parquetSchema } from 'hyparquet';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { AuditabilityBackdrop } from '../client/components/AuditabilityBackdrop.js';
import { auditabilityFor, auditabilityForFinding, indexAuditability, MART5_COLUMNS, MART5_OPTIONAL_COLUMNS } from './auditability.js';
import { buildCoreStoreFromTables } from './data-service.js';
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
  assert.match(legacy, /Combined differences reported: 12/);
  assert.match(legacy, /Official ballot-by-ballot records are unconfirmed/);
  assert.doesNotMatch(legacy, /Ballot-count check|Vote-count check|Margin check|reports archived: 0/);
  assertPlain(legacy);

  const splitDetails = auditabilityFor(buildCoreStoreFromTables({ mart5: await martRows(SPLIT) }), 2024, 'CO');
  const split = render(splitDetails);
  assert.match(split, /Risk-limiting hand check \(not binding\)/);
  assert.match(split, /Offices with hand-marked paper ballots: 200/);
  assert.equal(split.match(/Ballot-count check, total ballot difference: 0/g)?.length, 1);
  assert.match(split, /Vote-count check, total vote difference: 3/);
  assert.match(split, /Margin check, total margin difference: 9/);
  assert.match(split, /Official check reports archived: 1/);
  assert.match(split, /reports archived: 0/);
  assert.match(split, /records are in the archive for 3 places in this state/);
  assert.doesNotMatch(split, /Combined differences/);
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
  assert.match(first, /Hand-marked paper ballots: 1 of 1/);
  assert.match(first, /Ballot-marking machines: 1 of 1/);
  assert.match(first, /Paperless touch-screen machines: 1 of 1/);
  assert.match(first, /Statewide evidence/);
  assert.match(first, /Post-election check. The type of hand check is unspecified/);
  assert.match(first, /records are unconfirmed/);
  assert.doesNotMatch(first, /Fixed-share/);
  assertPlain(first);

  const second = render(auditabilityFor(store, 2024, 'CO', '08003'));
  assert.match(second, /Hand-marked paper ballots: 1 of 1/);
  assert.match(second, /Ballot-marking machines: 1 of 1/);
  assert.match(second, /Every voter is mailed a ballot: 1 of 1/);
  assert.match(render(auditabilityFor(store, 2024, 'CO')), /Paperless touch-screen machines: 2 of 3/);
  assert.match(render(auditabilityFor(store, 2022, 'CO', '08003')), /Equipment information is unavailable/);

  const finding = { year: 2024, stateAbbr: 'CO', statesNamed: ['CO', 'UT'], countyFips: null } as FindingCardSummary;
  assert.equal(auditabilityForFinding(store, finding), undefined);
  const multi = render(undefined, 2);
  assert.match(multi, /This finding covers 2 states/);
  assert.match(multi, /See how ballots were marked on each state’s page/);
  assert.match(multi, /See the published check counts for each state/);
  assert.doesNotMatch(multi, /unavailable/);
});

test('each ineligible archive row leaves county ballot records unconfirmed', () => {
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
    assert.match(onPage({ ...county, ...change }), /records are unconfirmed/, name);
  }
  assert.match(onPage(county), /records are in the archive for this county/);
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
  assert.match(text, /Hand-marked paper ballots: 1 of 2/);
  assert.match(text, /Ballot-marking machines: 2 of 2/);
  assert.match(text, /Ballot-marking machines for all voters: 1 of 2/);
  assertPlain(text);
});
