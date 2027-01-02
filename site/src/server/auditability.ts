import { boolVal, cleanNumeric, str } from './analytics.js';
import type { CoreStore } from './core-store.js';
import { loadOptionalParquetTable } from './sources.js';
import type { AuditabilityDetails, FindingCardSummary } from './types.js';
import { isPaperlessForAll } from './paperless.js';

type Row = Record<string, unknown>;

export const MART5_COLUMNS = [
  'Year', 'State_Abbr', 'eavs_jurisdiction_count', 'eavs_paperless_dre_jurisdictions',
  'eavs_paperless_dre_voter_share', 'eavs_epb_voter_share', 'vv_jurisdiction_count', 'vv_paperless_dre_count',
  'vv_has_audit_law', 'vv_has_rla', 'vv_audit_is_binding', 'vv_all_ballots_audited', 'vv_audit_main_text',
  'state_rla_contests_audited', 'state_rla_batches_or_precincts_audited', 'state_rla_total_abs_variance',
  'state_rla_source', 'has_state_rla_audit_data',
] as const;

export const MART5_OPTIONAL_COLUMNS = [
  'vv_hmpb_jurisdiction_count', 'vv_universal_bmd_jurisdiction_count', 'vv_audit_main_code',
  'vv_standalone_paperless_dre_count', 'vv_hybrid_paperless_dre_count',
  'state_rla_manifest_abs_variance', 'state_rla_tally_abs_variance', 'state_rla_margin_abs_variance',
  // Some active releases predate the archive inventory, independently of the split check results.
  'silver_official_audit_pdf_count', 'silver_official_canvass_pdf_count',
  'silver_official_cvr_jurisdiction_count', 'has_silver_official_cvr', 'vv_audit_binding_text',
] as const;

export const INVENTORY_COLUMNS = [
  'State_Abbr', 'fips_10_digit', 'verifier_ed_marking_method', 'verifier_primary_manufacturer',
  'verifier_has_paperless_dre', 'verifier_all_mail_ballot',
] as const;

export async function loadAuditabilityInputs(year: number) {
  const [crosswalk, coverage] = await Promise.all([
    loadOptionalParquetTable(`verified-voting-dre-audit-${year}-jurisdiction`, ['eavs_row_id', 'State_Abbr', 'fips_10_digit']),
    loadOptionalParquetTable('silver-election-data-coverage', [
      'Year', 'State_Abbr', 'county_fips_2022', 'election_type', 'geo_grain',
      'has_official_cvr', 'official_audit_pdf_count', 'official_canvass_pdf_count',
    ]),
  ]);
  return { crosswalk, coverage };
}

export function byStateYear(rows: Row[]) {
  const index = new Map<string, Row>();
  for (const row of rows) {
    const year = cleanNumeric(row.Year);
    const state = str(row.State_Abbr).toUpperCase();
    if (year && state) index.set(`${year}:${state}`, row);
  }
  return index;
}

const LABELS = {
  hand: 'Paper ballots that voters fill in by hand',
  machine: 'Machines that mark a paper ballot for the voter',
  universalMachine: 'Machines that mark a paper ballot, for all voters',
  paperRecord: 'Touch-screen machines that print a paper record',
  paperless: 'Touch-screen machines that keep no paper record',
  paperlessHelp: 'Machines for voters with a disability that keep no paper record',
  mail: 'A mail ballot for every voter',
  unknown: 'Way of voting not recorded',
} as const;
type Method = keyof typeof LABELS;
type Marking = { offices: number; methods: Map<Method, number> };

function methodsOf(row: Row): Method[] {
  const method = str(row.verifier_ed_marking_method);
  const methods: Method[] = [];
  const hasPaperlessFlag = boolVal(row.verifier_has_paperless_dre) === true;
  // Without a recorded primary marking method, a paperless flag cannot claim "For most votes".
  const paperless = isPaperlessForAll(row) || (!method && hasPaperlessFlag);
  // Elsewhere the machine without paper is there for voters with a disability: a part of the ballot scanner (Oklahoma), or
  // a touch screen at the polling place or the curb (14 counties of Texas in 2024, 9 of them named only by the equipment flag).
  const paperlessHelp = !paperless && Boolean(method) && (/without VVPAT/.test(method) || hasPaperlessFlag);
  if (method.startsWith('Hand marked paper ballots')) methods.push('hand');
  if (/Ballot Marking Devices|\bBMDs\b/.test(method)) methods.push('machine');
  // Never claim paper-marking machines are "for all voters" when machines without paper are also used here (e.g., 9 TX counties).
  if (/^Ballot Marking Devices for all voters$/i.test(method) && !paperlessHelp) methods.push('universalMachine');
  if (paperlessHelp) methods.push('paperlessHelp');
  if (paperless) methods.push('paperless');
  if (/DREs with VVPAT/.test(method)) methods.push('paperRecord');
  if (!methods.length) methods.push('unknown');
  if (boolVal(row.verifier_all_mail_ballot) || /^yes$/i.test(str(row.verifier_all_mail_ballot))) methods.push('mail');
  return methods;
}

type EquipmentStore = Pick<CoreStore, 'vvInventory' | 'equipmentYear' | 'officesByStateYear'>;
export function indexAuditability(store: EquipmentStore, inputs?: Awaited<ReturnType<typeof loadAuditabilityInputs>>) {
  const crosswalk = new Map<string, Row[]>();
  for (const row of inputs?.crosswalk ?? []) {
    const state = str(row.State_Abbr);
    const key = str(row.fips_10_digit);
    if (!state || !key) continue;
    const id = `${state}:${key}`;
    const entries = crosswalk.get(id);
    if (entries) entries.push(row);
    else crosswalk.set(id, [row]);
  }
  const counties = new Map<string, string | null>();
  const officeCounties = new Map<string, string | null>();
  for (const offices of store.officesByStateYear.values()) {
    for (const office of offices) {
      if (office.year === store.equipmentYear) officeCounties.set(`${office.stateAbbr}:${office.surveyRow}`, office.statewide ? null : office.countyFips);
    }
  }
  for (const [key, rows] of crosswalk) {
    const matches = new Set(rows.map((r) => officeCounties.get(`${r.State_Abbr}:${str(r.eavs_row_id)}`)));
    if (matches.size === 1) counties.set(key, [...matches][0] ?? null);
  }
  const marking = new Map<string, Marking>();
  const inventory = new Map<string, Set<Method>>();
  for (const row of store.vvInventory) {
    const state = str(row.State_Abbr);
    const key = str(row.fips_10_digit);
    if (!state || !key) continue;
    const id = `${state}:${key}`;
    const methods = inventory.get(id) ?? new Set<Method>();
    for (const method of methodsOf(row)) methods.add(method);
    inventory.set(id, methods);
  }
  for (const [id, methods] of inventory) {
    if (methods.has('paperless') || methods.has('paperlessHelp')) methods.delete('universalMachine');
    if (methods.has('paperless')) methods.delete('paperlessHelp');
    const state = id.split(':')[0]!;
    const county = counties.get(id);
    for (const key of county ? [state, `${state}:${county}`] : [state]) {
      const tally = marking.get(key) ?? { offices: 0, methods: new Map<Method, number>() };
      tally.offices++;
      for (const method of methods) {
        tally.methods.set(method, (tally.methods.get(method) ?? 0) + 1);
      }
      marking.set(key, tally);
    }
  }
  const countyRecords = new Map<string, Row>();
  for (const row of inputs?.coverage ?? []) {
    const fips = str(row.county_fips_2022);
    if (row.election_type === 'general' && row.geo_grain === 'county' && /^\d{5}$/.test(fips)) {
      countyRecords.set(`${row.Year}:${row.State_Abbr}:${fips}`, row);
    }
  }
  return { marking, countyRecords };
}

/** Verified Voting's answers on whether the check can change the result. Releases without them only have a yes, or a no that covers the other three. */
const CHANGES: Readonly<Record<string, string>> = {
  Binding: ' It can change the official result.',
  'Binding on Totals, Not Outcomes': ' It can correct the vote counts, but not change who won.',
  'Not Binding': " It can't change the official result.",
  'No Guidance': " The rules don't say whether it can change the result.",
};

function law(row: Row | undefined, required: boolean | null): string {
  const code = str(row?.vv_audit_main_code);
  const wording = str(row?.vv_audit_main_text);
  const changes = CHANGES[str(row?.vv_audit_binding_text)] ?? (boolVal(row?.vv_audit_is_binding) ? CHANGES.Binding! : '');
  if (code === 'ANON' || (!code && boolVal(row?.vv_has_audit_law) === false)) return 'No. Verified Voting, a nonprofit, lists no such law here.';
  if (code === 'ARLA' || (!code && boolVal(row?.vv_has_rla))) {
    return `Yes, a risk-limiting audit. It compares as many paper ballots with the count as it takes to be confident in who won.${changes}`;
  }
  if (code === 'AODP' || /optional|discretionary|partial/i.test(wording)) {
    if (required === false) return `Not after every election. Some officials or political parties can ask for one.${changes}`;
    if (required === true) return `Yes, but the check covers only some places, or officials choose how it is done.${changes}`;
    return `Optional or partial: the check may happen only if asked, cover only some places, or leave how it is done to officials.${changes}`;
  }
  if (code === 'APEA' || boolVal(row?.vv_has_audit_law)) return `Yes, a check of some of the ballots.${changes}`;
  return NOT_HERE;
}

/** For one place and election. We collect only part of what states publish, so a gap says nothing about the place. */
const NOT_HERE = 'Not in our tables.';
const n = (value: number) => value.toLocaleString('en-US');
const tally = (row: Row | undefined, fields: Array<[string, string]>, least = 0) =>
  fields.flatMap(([field, label]) => {
    const value = cleanNumeric(row?.[field]);
    return value === null || value < least ? [] : [`${label}: ${n(value)}`];
  });

function checkResults(row?: Row): string[] {
  const splits = tally(row, [
    ['state_rla_manifest_abs_variance', 'Difference between the ballots listed and the ballots recorded'],
    ['state_rla_tally_abs_variance', 'Votes that people and machines counted differently'],
    ['state_rla_margin_abs_variance', 'Votes by which the winning margin changed'],
  ]);
  return [
    ...tally(row, [
      ['state_rla_contests_audited', 'Contests checked'],
      ['state_rla_batches_or_precincts_audited', 'Batches or precincts checked'],
    ]),
    ...(splits.length ? splits : tally(row, [['state_rla_total_abs_variance', 'All differences added up']])),
    // None in our archive doesn't mean that nobody checked.
    ...tally(row, [
      ['silver_official_audit_pdf_count', 'Official reports of checks in our archive'],
      ['silver_official_canvass_pdf_count', 'Official reports on the final count in our archive'],
    ], 1),
  ];
}

/** Whether each vote leaves paper that people can check. */
function paperAnswer({ offices, methods }: Marking): string {
  const of = (method: Method) => methods.get(method) ?? 0;
  const where = (count: number) => (count === offices ? `In all ${n(offices)} election offices` : `In ${n(count)} of ${n(offices)} election offices`);
  if (of('paperless')) {
    const alone = !of('hand') && !of('machine') && !of('paperRecord');
    const answer = `Not for every vote. ${offices > 1 ? `${where(of('paperless'))}, the voting machines` : alone ? 'The voting machines here' : 'Some voting machines here'} keep no paper record.`;
    return of('paperlessHelp') ? `${answer} In ${n(of('paperlessHelp'))} more, only the machine for voters with a disability keeps none.` : answer;
  }
  if (of('paperlessHelp')) return `For most votes. ${offices > 1 ? `${where(of('paperlessHelp'))}, voters` : 'Voters'} with a disability can use a machine that keeps no paper record.`;
  if (of('unknown')) return `Not recorded for ${offices === 1 ? 'this office' : `${n(of('unknown'))} of ${n(offices)} election offices`}.`;
  return 'Yes. Verified Voting, a nonprofit, lists no voting machines without a paper record here.';
}

/** State-level fallback when office-by-office equipment inventory is absent for the requested election. */
function paperFromMart5(row: Row | undefined): string | null {
  const offices = cleanNumeric(row?.vv_jurisdiction_count);
  const standalone = cleanNumeric(row?.vv_standalone_paperless_dre_count);
  const hybrid = cleanNumeric(row?.vv_hybrid_paperless_dre_count);
  const paperless = cleanNumeric(row?.vv_paperless_dre_count);
  const where = (count: number) => (offices && count === offices ? `In all ${n(offices)} election offices`
    : offices ? `In ${n(count)} of ${n(offices)} election offices`
    : `In ${n(count)} election ${count === 1 ? 'office' : 'offices'}`);
  if (standalone !== null && standalone > 0) {
    return `Not for every vote. ${offices === 1 ? 'Some or all voting machines here' : `${where(standalone)}, some or all voting machines`} keep no paper record.`;
  }
  if (hybrid !== null && hybrid > 0) {
    return `For most votes. ${offices === 1 ? 'Voters' : `${where(hybrid)}, voters`} with a disability can use a machine that keeps no paper record.`;
  }
  if (standalone === 0 && hybrid === 0 && (paperless === null || paperless === 0) && offices !== null && offices > 0) {
    return 'Yes. Verified Voting, a nonprofit, lists no voting machines without a paper record here.';
  }
  if (paperless !== null && offices !== null && offices > 0) {
    if (paperless === 0) return 'Yes. Verified Voting, a nonprofit, lists no voting machines without a paper record here.';
    return `Not for every vote. ${offices === 1 ? 'Some voting machines here' : `${where(paperless)}, some voting machines`} keep no paper record.`;
  }
  return null;
}

export function auditabilityFor(store: CoreStore, year: number, state: string, county?: string | null): AuditabilityDetails {
  const row = store.mart5ByStateYear.get(`${year}:${state}`);
  const key = county ? `${state}:${county}` : state;
  const inventory = year === store.equipmentYear ? store.auditability.marking.get(key) : undefined;
  const marking = inventory ? Object.entries(LABELS).flatMap(([method, label]) => {
    const count = inventory.methods.get(method as Method);
    if (!count || (method === 'machine' && inventory.methods.get('universalMachine') === count)) return [];
    return [inventory.offices === 1 ? label : `${label}: ${n(count)} of ${n(inventory.offices)} offices`];
  }) : county ? [] : tally(row, [
    ['vv_hmpb_jurisdiction_count', 'Offices where voters fill in paper ballots by hand'],
    ['vv_universal_bmd_jurisdiction_count', 'Offices where a machine marks the paper ballot for all voters'],
  ]);
  const countyRow = county ? store.auditability.countyRecords.get(`${year}:${key}`) : undefined;
  const hasRecords = boolVal(county ? countyRow?.has_official_cvr : row?.has_silver_official_cvr);
  const places = cleanNumeric(row?.silver_official_cvr_jurisdiction_count);
  const records = hasRecords
    ? `Yes. We have the official file of the votes on each ballot, without names, for ${county ? 'this county' : places ? `${n(places)} ${places === 1 ? 'place' : 'places'} in this state` : 'places in this state'}. Our tables give only totals from it.`
    : NOT_HERE;
  const countyResults = tally(countyRow, [
    ['official_audit_pdf_count', 'Official reports of checks in our archive'],
    ['official_canvass_pdf_count', 'Official reports on the final count in our archive'],
  ], 1);
  const paper = inventory
    ? paperAnswer(inventory)
    : (!county ? paperFromMart5(row) : null) ?? (marking.length
      ? 'Our tables list marking methods below, not whether every machine keeps a paper record.'
      : NOT_HERE);
  return {
    paper, marking,
    law: law(row, boolVal(store.lawPanelByStateYear.get(`${year}:${state}`)?.vv_audit_statute_required_flag)),
    results: checkResults(row), countyResults, records, county: Boolean(county),
    voteCountDifference: cleanNumeric(row?.state_rla_tally_abs_variance),
  };
}

export function auditabilityForFinding(store: CoreStore, finding: FindingCardSummary): AuditabilityDetails | undefined {
  const states = new Set([...finding.statesNamed, ...(finding.stateAbbr ? [finding.stateAbbr] : [])]);
  if (states.size !== 1) return undefined;
  const state = [...states][0]!;
  return auditabilityFor(store, finding.year, state, finding.countyFips);
}
