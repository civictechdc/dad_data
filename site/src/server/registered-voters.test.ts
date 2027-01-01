// Which voters a place's total of registered voters counts, and what the pages say when it leaves out the inactive ones.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';
import { createElement } from 'react';
import { ActiveOnlyYears } from '../client/components/ActiveOnly.js';
import { COUNT_OF, label } from './changed-numbers.js';
import { readOffices } from './data-service.js';
import { hasExcludedLocalAnswers, heldBackForOffice, inactiveHeldFromCorrections, type HeldCount } from './held-back.js';
import { activeOnlyNote, shownTotals } from './missing.js';
import { readCounts, type Office } from './offices.js';

const office = (
  regist_tot: number,
  regist_actv: number,
  regist_inctv: number | null,
  wrong: HeldCount[] = [],
  inactiveHeld = false,
) =>
  ({
    ...readCounts({ regist_tot, regist_actv, regist_inctv }),
    held: new Set(wrong),
    ...(inactiveHeld && { inactiveHeld: true }),
  }) as unknown as Office;

test('a total that equals the active voters says that it leaves out the inactive ones', () => {
  const [both, activeOnly] = [office(120, 100, 20), office(100, 100, 20)];
  assert.equal(activeOnlyNote([both]), null);
  assert.match(activeOnlyNote([activeOnly])!, /^Active voters only\. Inactive voters/);
  assert.match(activeOnlyNote([both, activeOnly, both])!, /^Active voters only at 1 of 3 offices\. /);
  assert.match(shownTotals(100, 50, null, [activeOnly]).activeOnly!, /can still vote/);
  assert.ok(!('activeOnly' in shownTotals(120, 50, null, [both])));
});

test('it says nothing where that changes little, or where we cannot tell', () => {
  assert.equal(activeOnlyNote([office(1000, 1000, 5)]), null);
  assert.equal(activeOnlyNote([office(100, 100, 20), office(90_000, 80_000, 10_000)]), null);
  assert.equal(activeOnlyNote([office(100, 100, null)]), null, 'no count of inactive voters');
  assert.equal(activeOnlyNote([office(100, 100, 0)]), null, 'no inactive voters');
  assert.equal(activeOnlyNote([office(100, 100, -99)]), null, 'EAVS -99 sentinel on regist_inctv');
  assert.equal(activeOnlyNote([office(100, 100, -88)]), null, 'EAVS -88 sentinel on regist_inctv');
  assert.equal(
    activeOnlyNote([{ registered: 100, active: 100, inactive: -99, held: new Set() } as unknown as Office]),
    null,
    'negative inactive value directly on Office must not trigger active-only',
  );
  assert.equal(activeOnlyNote([office(100, 100, 20, ['registered'])]), null, 'the total is on the list of wrong numbers');
  assert.equal(
    activeOnlyNote([office(26_724, 26_724, 5_410, ['active'])]),
    null,
    'regist_actv is blanked as inconsistent (e.g. TX 2016 Anderson County)',
  );
  assert.equal(
    activeOnlyNote([office(1_206, 1_206, 1_284, [], true)]),
    null,
    'regist_inctv is blanked as inconsistent (inactiveHeld)',
  );
  assert.ok(!('activeOnly' in shownTotals(null, 50, null, [office(100, 100, 20)])), 'there is no total to explain');
});

test('corrections blanking regist_actv or regist_inctv prevent false active-only labels without flipping county exclusions', () => {
  // Real corrections.csv rows: TX 2016 Anderson County (regist_actv blanked), plus the 3 regist_inctv-only rows
  // (SD 2012 Campbell County, VT 2010 Bolton, CA 2008 Yolo County).
  const [anderson, campbell, bolton, yolo, smallHealthy] = readOffices(
    [
      {
        eavs_row_id: '2016|TX|4800100000|ANDERSON COUNTY',
        Year: 2016,
        State_Abbr: 'TX',
        FIPSCode: '4800100000',
        Jurisdiction_Name: 'ANDERSON COUNTY',
        county_fips: '48001',
        regist_tot: 26_724,
        regist_actv: 26_724,
        regist_inctv: 5_410,
      },
      {
        eavs_row_id: '2012|SD|4602100000|CAMPBELL COUNTY',
        Year: 2012,
        State_Abbr: 'SD',
        FIPSCode: '4602100000',
        Jurisdiction_Name: 'CAMPBELL COUNTY',
        county_fips: '46021',
        regist_tot: 1_206,
        regist_actv: 1_206,
        regist_inctv: 1_284,
      },
      {
        eavs_row_id: '2010|VT|5000706550|BOLTON',
        Year: 2010,
        State_Abbr: 'VT',
        FIPSCode: '5000706550',
        Jurisdiction_Name: 'BOLTON',
        county_fips: '50007',
        regist_tot: 800,
        regist_actv: 800,
        regist_inctv: 900,
      },
      {
        eavs_row_id: '2008|CA|0611300000|YOLO COUNTY',
        Year: 2008,
        State_Abbr: 'CA',
        FIPSCode: '0611300000',
        Jurisdiction_Name: 'YOLO COUNTY',
        county_fips: '06113',
        regist_tot: 106_295,
        regist_actv: 106_295,
        regist_inctv: 260_088,
      },
      {
        eavs_row_id: '2012|SD|4699900000|SYNTHETIC COUNTY',
        Year: 2012,
        State_Abbr: 'SD',
        FIPSCode: '4699900000',
        Jurisdiction_Name: 'SYNTHETIC COUNTY',
        county_fips: '46999',
        regist_tot: 10_000,
        regist_actv: 10_000,
        regist_inctv: 50,
      },
    ],
    new Map(),
    [],
  );

  // TX 2016 Anderson County: active is held -> never labeled active-only.
  assert.equal(anderson!.held.has('active'), true);
  assert.equal(activeOnlyNote([anderson!]), null);

  // Campbell SD 2012, Bolton VT 2010, Yolo CA 2008: inactiveHeld is set, never labeled active-only,
  // and must NOT flip heldInCounty or hasExcludedLocalAnswers.
  for (const heldInactiveOffice of [campbell!, bolton!, yolo!]) {
    assert.equal(heldInactiveOffice.inactiveHeld, true, heldInactiveOffice.surveyRow);
    assert.equal(heldInactiveOffice.held.size, 0, `${heldInactiveOffice.surveyRow} must not add to held`);
    assert.equal(heldInactiveOffice.heldInCounty.size, 0, `${heldInactiveOffice.surveyRow} must not add to heldInCounty`);
    assert.equal(hasExcludedLocalAnswers([heldInactiveOffice], []), false, `${heldInactiveOffice.surveyRow} must not flip hasExcludedLocalAnswers`);
    assert.equal(activeOnlyNote([heldInactiveOffice]), null, `${heldInactiveOffice.surveyRow} must not be labeled active-only`);
  }

  // Held-back regist_inctv must also be excluded from the inactive sum across offices:
  // smallHealthy alone has 50 / 10,000 = 0.5% (< 1%), while adding Campbell's 1,284 would wrongly cross 1%.
  assert.equal(activeOnlyNote([smallHealthy!, campbell!]), null);
  assert.equal(activeOnlyNote([smallHealthy!, yolo!]), null);

  // Wildcard and non-blank rows in inactiveHeldFromCorrections behave as expected.
  const syntheticHeld = inactiveHeldFromCorrections([
    { Year: '2020', State_Abbr: 'XX', level: 'row', action: 'blank', FIPSCode: '9900100000', Jurisdiction_Name: 'A', columns: 'regist_*' },
    { Year: '2020', State_Abbr: 'XX', level: 'county_total', action: 'blank', FIPSCode: '', Jurisdiction_Name: '', columns: 'regist_inctv' },
    { Year: '2020', State_Abbr: 'XX', level: 'row', action: 'set', FIPSCode: '9900200000', Jurisdiction_Name: 'B', columns: 'regist_inctv' },
  ]);
  assert.equal(syntheticHeld.has('2020:XX:9900100000'), true);
  assert.equal(syntheticHeld.has('2020:XX:9900200000'), false);
  assert.equal(heldBackForOffice(2012, 'SD', '4602100000').inactiveHeld, true);
  assert.equal(heldBackForOffice(2012, 'SD', '4699900000').inactiveHeld, undefined);
});

test('the table of elections names the years that cannot be compared with the others', () => {
  const years = (...activeOnly: number[]) =>
    renderToStaticMarkup(createElement(ActiveOnlyYears, { history: [2008, 2010, 2016].map((year) => ({ year, shown: activeOnly.includes(year) ? { activeOnly: 'note' } : {} })) as never }));
  assert.match(years(2010, 2008), /In 2008 and 2010, offices here gave only active voters as registered/);
  assert.equal(years(), '');
  assert.equal(years(2008, 2010, 2016), '', 'every year counts the same voters');
});

test('every answer that a page can mark has a name', () => {
  for (const count of COUNT_OF.values()) assert.match(label(count), /^[A-Z]/, count);
  assert.ok(!COUNT_OF.has('regist_inctv'), 'the inactive voters stand on no page');
});
