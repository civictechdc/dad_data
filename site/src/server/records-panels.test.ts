// What the records page says is missing: only numbers that no office of a state gave, and which states' voting machines can't be compared.
import assert from 'node:assert/strict';
import test from 'node:test';
import { buildCoreStoreFromTables, type CoreStoreTableInputs } from './data-service.js';
import { equipmentGapPanels, missingForStatesPanels } from './records-panels.js';

const NAMES = { AL: 'Alabama', GA: 'Georgia', IA: 'Iowa', PR: 'Puerto Rico' };
const fipsOf = { AL: '01', GA: '13', IA: '19', PR: '72' };
type State = keyof typeof NAMES;
const storeWith = (inputs: Partial<CoreStoreTableInputs> = {}) =>
  buildCoreStoreFromTables({
    dimStates: Object.entries(NAMES).map(([State_Abbr, state_full]) => ({ State_Abbr, state_full, state_fips: fipsOf[State_Abbr as State], is_territory: State_Abbr === 'PR' })),
    dimCounties: [], errataRows: [], ericTimeline: [],
    mart3: [{ Year: 2024, State_Abbr: 'AL', county_fips_2022: '01001' }],
    ...inputs,
  });

const ALL = ['regist_tot', 'regist_actv', 'remov_tot', 'remov_novote', 'turnout_tot', 'turnout_ed', 'turnout_ev', 'mail_trans_tot', 'mail_ret', 'mail_rej_tot',
  'trans_tot', 'retrn_tot', 'rej_tot', 'prov_tot', 'prov_rej', 'prov_countfull', 'prov_countpart', 'dropbox_tot', 'pollplace_ed_tot', 'pworker_tot'];
/** An office that answers every question, apart from the ones it gives a code for. */
function office(abbr: State, place: number, codes: Record<string, number | null> = {}) {
  const FIPSCode = `${fipsOf[abbr]}00${place}00000`;
  const id = { eavs_row_id: `2024|${abbr}|${FIPSCode}|PLACE ${place}|1`, Year: 2024, State_Abbr: abbr };
  return {
    survey: { ...id, FIPSCode, Jurisdiction_Name: `PLACE ${place}`, county_fips: FIPSCode.slice(0, 5), ...Object.fromEntries(ALL.map((c) => [c, c in codes ? null : 10])) },
    codes: { ...id, ...codes },
  };
}
const panelOf = (offices: Array<ReturnType<typeof office>>, unanswered: CoreStoreTableInputs['unanswered'] = []) =>
  missingForStatesPanels(storeWith({ timeseries: offices.map((o) => o.survey), answerCodes: offices.map((o) => o.codes), unanswered }))[0];

test('a number is missing for a state only if the question applies there and no office gave one', () => {
  const panel = panelOf([
    // No number in Alabama, marked "not available" by one office and left blank by the other. In Georgia one office has it.
    office('AL', 1, { pworker_tot: -99, dropbox_tot: -88 }), office('AL', 3, { pworker_tot: null, dropbox_tot: -88 }),
    office('GA', 1, { pworker_tot: -99, turnout_ed: -99 }), office('GA', 3, { turnout_ed: -99 }),
    // The question applies to one office of two, and that one has no number.
    office('IA', 1, { pworker_tot: -99, dropbox_tot: -88 }), office('IA', 3, { pworker_tot: -88, dropbox_tot: -77 }),
    // A territory isn't in the list.
    office('PR', 1, { pworker_tot: -99, mail_ret: -99 }),
  ])!;
  assert.deepEqual(panel.table!.rows.map((r) => r.map((c) => c.text)), [
    ['Poll workers', '2 states: Alabama and Iowa'],
    ['People who voted in person on Election Day', '1 state: Georgia'],
  ]);
  assert.match(panel.text, /^We looked at 20 of the survey's counts.* For 2 of them, at least one state has no number at all.* gave one\.$/);
  // "Other" outcomes of provisional ballots are empty in every office here, and that is no gap.
  assert.ok(!JSON.stringify(panel).includes('another outcome'));
  assert.equal(panelOf([office('AL', 1)]), undefined);
});

test('a state that gave numbers we don’t use is not said to have given none', () => {
  const georgia = office('GA', 1);
  const unanswered = [{ eavs_row_id: georgia.survey.eavs_row_id, question: 'pworker_tot' }];
  const panel = panelOf([office('AL', 1, { pworker_tot: -99, mail_ret: -99 }), georgia], unanswered)!;
  assert.deepEqual(panel.table!.rows.map((r) => r[1]!.text), ['1 state: Alabama', '1 state: Alabama']);
  assert.match(panel.text, / Alabama lacks the most: 2 of the 20\.$/);
  assert.match(panel.note!, / Georgia did give numbers of poll workers, but they don’t look like real counts, so we don’t use them\.$/);
});

test('the voting machines that can’t be compared are listed by state', async () => {
  const row = (State_Abbr: State, dre_agreement_status: string) => ({ State_Abbr, dre_agreement_status });
  const load = async () => [
    row('AL', 'eavs_missing'), row('AL', 'eavs_missing'), row('GA', 'agree_no_paperless_dre'), row('IA', 'verifier_unmatched'), row('IA', 'agree_paperless_dre'),
    row('PR', 'eavs_missing'),
  ];
  const [panel] = await equipmentGapPanels(storeWith(), load);
  assert.deepEqual(panel!.table!.rows.map((r) => r.map((c) => c.text)), [
    ['Alabama', 'The survey’s question is blank for all 2 election offices.'], ['Iowa', 'Verified Voting’s list lacks 1 of its 2 election offices.'],
  ]);
  assert.match(panel!.text, /what 5 election offices told the federal survey.* For 3 of them we can’t\./);
  assert.deepEqual(await equipmentGapPanels(storeWith(), async () => [row('GA', 'agree_no_paperless_dre')]), []);
  assert.deepEqual(await equipmentGapPanels(storeWith(), async () => []), []);
});
