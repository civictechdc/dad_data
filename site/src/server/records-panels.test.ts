// What the records page says is missing: only numbers that no office of a state gave, and which states' voting machines can't be compared.
import assert from 'node:assert/strict';
import test from 'node:test';
import { buildCoreStoreFromTables, type CoreStoreTableInputs } from './data-service.js';
import { equipmentGapPanels, missingForStatesPanels } from './records-panels.js';

const NAMES = { AL: 'Alabama', DC: 'District of Columbia', GA: 'Georgia', HI: 'Hawaii', IA: 'Iowa', ME: 'Maine', PR: 'Puerto Rico', SD: 'South Dakota', WI: 'Wisconsin' };
const fipsOf = { AL: '01', DC: '11', GA: '13', HI: '15', IA: '19', ME: '23', PR: '72', SD: '46', WI: '55' };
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
/** An office that answers every question, apart from the ones it gives a code for; `values` overrides default 10s. */
function office(abbr: State, place: number, codes: Record<string, number | null> = {}, values: Record<string, number | null> = {}) {
  const FIPSCode = `${fipsOf[abbr]}00${place}00000`;
  const id = { eavs_row_id: `2024|${abbr}|${FIPSCode}|PLACE ${place}|1`, Year: 2024, State_Abbr: abbr };
  return {
    survey: {
      ...id,
      FIPSCode,
      Jurisdiction_Name: `PLACE ${place}`,
      county_fips: FIPSCode.slice(0, 5),
      ...Object.fromEntries(ALL.map((c) => [c, c in values ? values[c] : c in codes ? null : 10])),
    },
    codes: { ...id, ...codes },
  };
}
const panelOf = (offices: Array<ReturnType<typeof office>>, unanswered: CoreStoreTableInputs['unanswered'] = []) =>
  missingForStatesPanels(storeWith({ timeseries: offices.map((o) => o.survey), answerCodes: offices.map((o) => o.codes), unanswered }))[0];

test('a number is missing for a state only if the question applies to most voters and no office gave one', () => {
  const panel = panelOf([
    // No number in Alabama, marked "not available" by one office and left blank by the other. In Georgia one office has it.
    office('AL', 1, { pworker_tot: -99, dropbox_tot: -88 }), office('AL', 3, { pworker_tot: null, dropbox_tot: -88 }),
    office('GA', 1, { pworker_tot: -99, turnout_ed: -99 }), office('GA', 3, { turnout_ed: -99 }),
    // The question applies to half of voters (one of two equal offices), and that one has no number.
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

test('mostly not-applicable states with a tiny or zero-voter -99 outlier do not show up as whole-state missing', () => {
  // Hawaii/Kalawao pattern: 100% of voters in -88 counties plus 1 zero-voter -99 outlier.
  // Maine/UOCAVA pattern: 99.5% of voters in -88 offices plus 1 tiny 0.5% -99 outlier.
  const panel = panelOf([
    office('HI', 1, { pollplace_ed_tot: -88 }, { regist_tot: 500_000, turnout_tot: 300_000 }),
    office('HI', 2, { pollplace_ed_tot: -99 }, { regist_tot: 0, turnout_tot: 0 }),
    office('ME', 1, { prov_rej: -88 }, { regist_tot: 199_000, turnout_tot: 150_000 }),
    office('ME', 2, { prov_rej: -99 }, { regist_tot: 1_000, turnout_tot: 500 }),
  ]);
  assert.equal(panel, undefined);
});

test('-66 not-asked and genuine 0 counts are not flagged as missing', () => {
  const panel = panelOf([
    office('AL', 1, { dropbox_tot: -66 }, { pollplace_ed_tot: 0 }),
    office('AL', 2, { dropbox_tot: -66 }, { pollplace_ed_tot: 0 }),
  ]);
  assert.equal(panel, undefined);
});

test('worked-out legal_minimum counts are noted separately, while whole_state zeros and 1-of-N outliers remain missing', () => {
  const ga1 = office('GA', 1, {}, { regist_tot: 50_000 });
  const ga2 = office('GA', 2, {}, { regist_tot: 50_000 });
  const sd1 = office('SD', 1, {}, { regist_tot: 40_000, turnout_ev: 0 });
  const sd2 = office('SD', 2, {}, { regist_tot: 60_000, turnout_ev: 0 });
  // Outlier state: 1 tiny office has legal_minimum (1% of voters) while 99% of voters answered -99.
  const ia1 = office('IA', 1, {}, { regist_tot: 1_000 });
  const ia2 = office('IA', 2, { pworker_tot: -99 }, { regist_tot: 99_000 });
  const unanswered = [
    { eavs_row_id: ga1.survey.eavs_row_id, question: 'pworker_tot', reason: 'legal_minimum' },
    { eavs_row_id: ga2.survey.eavs_row_id, question: 'pworker_tot', reason: 'legal_minimum' },
    { eavs_row_id: sd1.survey.eavs_row_id, question: 'turnout_ev', reason: 'whole_state' },
    { eavs_row_id: sd2.survey.eavs_row_id, question: 'turnout_ev', reason: 'whole_state' },
    { eavs_row_id: ia1.survey.eavs_row_id, question: 'pworker_tot', reason: 'legal_minimum' },
  ];
  const panel = panelOf([office('AL', 1, { pworker_tot: -99, mail_ret: -99 }), ga1, ga2, sd1, sd2, ia1, ia2], unanswered)!;
  assert.deepEqual(panel.table!.rows.map((r) => r.map((c) => c.text)), [
    ['Poll workers', '2 states: Alabama and Iowa'],
    ['People who voted early in person', '1 state: South Dakota'],
    ['Mail ballots sent back', '1 state: Alabama'],
  ]);
  assert.match(panel.text, / Alabama lacks the most: 2 of the 20\.$/);
  assert.match(panel.note!, / Georgia did give numbers of poll workers, but they look worked out rather than counted, so we don’t use them\.$/);
  assert.ok(!panel.note!.includes('South Dakota did give numbers'));
  assert.ok(!panel.note!.includes('Iowa did give numbers'));
});

test('a D.C.-only missing count renders "District of Columbia" without a redundant prefix', () => {
  const panel = panelOf([office('DC', 1, { dropbox_tot: -99 })])!;
  assert.deepEqual(panel.table!.rows.map((r) => r.map((c) => c.text)), [
    ['Drop boxes', 'District of Columbia'],
  ]);
});

test('the voting machines that can’t be compared are listed by state with dynamic year, case normalization, and alphabetical tie-breaking', async () => {
  const row = (State_Abbr: string, dre_agreement_status: string) => ({ State_Abbr, dre_agreement_status });
  let seenYear: number | undefined;
  const load = async (year: number) => {
    seenYear = year;
    return [
      row('al', 'eavs_missing'), row('AL', 'eavs_missing'),
      row('GA', 'agree_no_paperless_dre'),
      row('wi', 'verifier_unmatched'), row('WI', 'agree_paperless_dre'),
      row('HI', 'eavs_missing'),
      row('PR', 'eavs_missing'),
    ];
  };
  const [panel] = await equipmentGapPanels(storeWith({ equipmentYear: 2026 }), load);
  assert.equal(seenYear, 2026);
  assert.deepEqual(panel!.table!.rows.map((r) => r.map((c) => c.text)), [
    ['Alabama', 'The survey’s question is blank for all 2 election offices.'],
    ['Hawaii', 'The survey’s question is blank for its only election office.'],
    ['Wisconsin', 'Verified Voting’s list lacks 1 of its 2 election offices.'],
  ]);
  assert.match(panel!.text, /what 6 election offices told the federal survey.* For 4 of them we can’t\./);
  assert.equal(panel!.link?.to, '/data/verified-voting-dre-audit-2026-jurisdiction');
  assert.deepEqual(await equipmentGapPanels(storeWith(), async () => [row('GA', 'agree_no_paperless_dre')]), []);
  assert.deepEqual(await equipmentGapPanels(storeWith(), async () => []), []);
});
