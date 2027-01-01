// Where we hide some of a state's counties, the mail voting page shows the state's own totals, once the data has them.
import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore } from './core-store.js';
import { darkGoldMailPanels } from './topic-panels.js';

const store = {
  statesByAbbr: new Map([['CA', { name: 'California' }], ['GA', { name: 'Georgia' }], ['ME', { name: 'Maine' }]]),
  countiesByFips: new Map(),
} as unknown as CoreStore;

const county = (abbr: string, fips: string, channel: string, returned: number | null, rejected: number | null) => ({
  Year: 2026, election_id: '2026_general', State_Abbr: abbr, county_fips_2022: fips, mail_channel: channel,
  source_granularity: abbr === 'CA' ? 'county_admin_aggregate' : 'ballot_level_panel', source_dataset_id: abbr,
  stage_4_returned: returned, stage_7_counted: returned === null || rejected === null ? null : returned - rejected,
  stage_8_rejected_total: rejected, funnel_identity_ok: true,
});
const total = (abbr: string, channel: string, returned: number | null, rejected: number | null, election = '2026_general') => ({
  Year: Number(election.slice(0, 4)), election_id: election, State_Abbr: abbr, mail_channel: channel, ballots_returned: returned,
  ballots_counted: returned === null || rejected === null ? null : returned - rejected, ballots_rejected: rejected,
});
const COUNTIES = [
  county('GA', '13001', 'domestic_mail', 500, 20), county('GA', '13003', 'domestic_mail', null, null),
  county('GA', '13001', 'uocava_mail', null, null), county('GA', '13003', 'uocava_mail', null, null),
  county('ME', '23001', 'domestic_mail', null, null), county('ME', '23003', 'uocava_mail', null, null),
  county('CA', '06001', 'mail_combined_unsplit', 980, 20), county('CA', '06003', 'mail_combined_unsplit', 1020, 20),
];
const panel = async (counties: object[], totals: object[]) =>
  (await darkGoldMailPanels(store, async (alias) =>
    (alias === 'mail-lifecycle-funnel-7state' ? counties : alias === 'mail-ballot-state-totals' ? totals : []) as never))[0]!;
const cells = (p: Awaited<ReturnType<typeof panel>>) => p.table!.rows.map((r) => [r[0]!.text, ...r.slice(2).map((c) => c.text)]);

test('a state with hidden counties shows its own totals, one for each kind of mail ballot', async () => {
  const shown = await panel(COUNTIES, [
    total('GA', 'domestic_mail', 10_000, 200), total('GA', 'uocava_mail', 1000, 80),
    total('ME', 'domestic_mail', 5000, 30), total('ME', 'uocava_mail', null, null),
    // Another election of the same state says nothing about this one.
    total('GA', 'domestic_mail', 99_999, 9, '2024_general'),
    // The counties that we show add up already.
    total('CA', 'mail_combined_unsplit', 1, 1),
  ]);
  assert.deepEqual(cells(shown), [
    ['Georgia (military and overseas)', '1,000', '80', '8.00%', 'Military and overseas only'],
    ['Georgia (without military and overseas)', '10,000', '200', '2.00%', 'Mail only (drop box separated)'],
    ['California', '2,000', '40', '2.00%', 'Mail and drop box combined'],
    ['Maine (without military and overseas)', '5,000', '30', '0.60%', 'Mail only (drop box separated)'],
    ['Maine (military and overseas)', 'Hidden', 'Hidden', 'Hidden', 'Military and overseas only'],
  ]);
  assert.match(shown.text, /tracked for 3 states,/);
  assert.match(shown.note!, /We hide some counts for Maine \(military and overseas\), because they could reveal groups of 1 to 10 ballots\. So we can’t give its total here\./);
});

test('without a total the state stays hidden, and contradicting counts stay marked', async () => {
  const hidden = ['Georgia', 'Hidden', 'Hidden', 'Hidden', 'Mail incl. military/overseas; drop box separated'];
  const georgia = COUNTIES.filter((r) => r.State_Abbr === 'GA');
  for (const totals of [[], [total('GA', 'domestic_mail', null, null), total('GA', 'uocava_mail', null, null)]]) {
    assert.deepEqual(cells(await panel(georgia, totals)), [hidden]);
  }
  const wrong = await panel([{ ...georgia[0]!, funnel_identity_ok: false }, ...georgia.slice(1)], [total('GA', 'domestic_mail', 10_000, 200)]);
  assert.deepEqual(cells(wrong)[0]!.slice(1, 4), ['Inconsistent', 'Inconsistent', 'Inconsistent']);
});
