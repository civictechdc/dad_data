/**
 * Post-election audit laws, real check outcomes (including optional Georgia contest-level RLA
 * summaries), and paperless-equipment intersections for `/topics/machines`.
 * Reuses `buildDreAuditSummary` and `store.mart5ByStateYear`; external reads use `loadOptional` DI.
 */
import { boolVal, cleanNumeric, str } from '../analytics.js';
import { buildDreAuditSummary, is50StateOrDc, type CoreStore } from '../core-store.js';
import type { LoadParquetOptions } from '../ddk-client.js';
import { countOf, countStates, joinWords } from '../narrative.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { DataPanel } from '../types.js';

type Row = Record<string, unknown>;
type PanelCell = NonNullable<DataPanel['table']>['rows'][number][number];
export type OptionalPanelLoader = (tableName: string, columns?: string[], options?: LoadParquetOptions) => Promise<Row[]>;

export const AUDIT_LAWS_BASE_COLUMNS = [
  'State_Abbr', 'audit_statute_required_flag', 'rla_authorized_or_required_flag',
] as const;
export const AUDIT_LAWS_OPTIONAL_COLUMNS = [
  'traditional_audit_flag', 'audit_law_modified_date',
] as const;
export const AUDIT_LAWS_COLUMNS = [...AUDIT_LAWS_BASE_COLUMNS, ...AUDIT_LAWS_OPTIONAL_COLUMNS] as const;
export const GA_RLA_COLUMNS = [
  'Year', 'State_Abbr', 'geo_code', 'county_fips_2022', 'report_scope', 'contest_name',
  'n_batches', 'sum_original', 'sum_audit', 'abs_diff', 'net_diff',
  'ballots_cast_original', 'ballots_cast_audit',
] as const;

const MAX_ROWS = 10;
const EXACT_AUDIT_CODE_LABELS: Readonly<Record<string, string>> = {
  APEA: 'Post-Election Audit',
  ARLA: 'Risk-Limiting Audit',
  AODP: 'Optional, Discretionary, or Partial',
  ANON: 'No Post-Election Audit Law',
};
/** Verified Voting's four groups in everyday words. */
const PLAIN_CATEGORY: Readonly<Record<string, string>> = {
  'Risk-Limiting Audit': 'Risk-limiting audit',
  'Post-Election Audit': 'Another check after the election',
  'Optional, Discretionary, or Partial': 'Optional or partial check',
  'No Post-Election Audit Law': 'No law about a check',
};
const plainCategory = (category: string) => PLAIN_CATEGORY[category] ?? category;
/** Many states publish their checks. We only have some of them, so an empty cell says nothing about the state. */
const NOT_HERE = 'Not in our tables';
const SCOPE_RANK: Readonly<Record<string, number>> = { county: 1, jurisdiction: 2, statewide: 3 };
const endSentence = (s: string) => (s.endsWith('.') ? s : `${s}.`);
const n = (v: number) => Math.round(v).toLocaleString('en-US');
const formatSigned = (v: number) => (v > 0 ? `+${n(v)}` : v < 0 ? `\u2212${n(Math.abs(v))}` : '0');
const statePath = (abbr: string) => `/places/${abbr.toLowerCase()}`;
const nameOf = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;
const byName = (store: CoreStore) => (a: string, b: string) => nameOf(store, a).localeCompare(nameOf(store, b));

function exactAuditCategory(row?: Row): string | null {
  return str(row?.vv_audit_main_text) || EXACT_AUDIT_CODE_LABELS[str(row?.vv_audit_main_code).toUpperCase()] || null;
}

function bindingSuffix(row?: Row, category?: string | null): string {
  if (category === 'No Post-Election Audit Law') return '';
  // A no here also covers states whose rules don't say, such as Georgia, so only a yes says something.
  return boolVal(row?.vv_audit_is_binding) ? ', can change the result' : '';
}

function auditLawsLink(store: CoreStore): NonNullable<DataPanel['link']> {
  return store.catalog?.tableMap?.has('verified-voting-audit-recount-laws')
    ? { label: 'Open state audit and recount laws', to: '/data/verified-voting-audit-recount-laws' }
    : { label: 'Open state audits and equipment table', to: '/data/mart-5-tech-audits-certification' };
}

function buildAuditLawsPanel(store: CoreStore, lawRows: Row[]): DataPanel | null {
  const yr = store.equipmentYear;
  const scopedLaws = lawRows.filter((r) => is50StateOrDc(store, str(r.State_Abbr).toUpperCase()));
  const lawByState = new Map(scopedLaws.map((r) => [str(r.State_Abbr).toUpperCase(), r]));
  const buckets = new Map<string, string[]>();
  const bindingStates: string[] = [];
  const allStates: string[] = [];
  const rlaBinding: string[] = [];
  const rlaNotBinding: string[] = [];
  let paInRla = false;
  let laInNone = false;

  for (const [key, row] of store.mart5ByStateYear) {
    if (!key.startsWith(`${yr}:`)) continue;
    const abbr = key.slice(String(yr).length + 1).toUpperCase();
    if (!is50StateOrDc(store, abbr)) continue;
    const category = exactAuditCategory(row);
    if (!category) continue;
    allStates.push(abbr);
    buckets.set(category, [...(buckets.get(category) ?? []), abbr]);
    const binding = boolVal(row.vv_audit_is_binding);
    if (binding === true) bindingStates.push(abbr);
    const code = str(row.vv_audit_main_code).toUpperCase();
    if (code === 'ARLA' || category === 'Risk-Limiting Audit') {
      (binding === true ? rlaBinding : rlaNotBinding).push(abbr);
      if (abbr === 'PA') paInRla = true;
    }
    if (abbr === 'LA' && (code === 'ANON' || category === 'No Post-Election Audit Law')) laInNone = true;
  }

  if (allStates.length > 0) {
    const bars = [...buckets.entries()]
      .map(([label, abbrs]) => ({ label: plainCategory(label), value: abbrs.length, formatted: countStates(abbrs) }))
      .sort((a, b) => b.value - a.value || a.label.localeCompare(b.label));
    const listNames = (abbrs: string[]) => joinWords(abbrs.sort(byName(store)).map((a) => nameOf(store, a)));
    const noLawAbbrs = buckets.get('No Post-Election Audit Law') ?? [];
    const updatedAfterAbbrs = [...new Set(
      scopedLaws
        .filter((r) => /^\d{4}-\d{2}-\d{2}$/.test(str(r.audit_law_modified_date)) && str(r.audit_law_modified_date) > `${yr}-12-31`)
        .map((r) => str(r.State_Abbr).toUpperCase()),
    )];
    const rlaParts = [
      rlaBinding.length ? `${listNames(rlaBinding)} (can change the result)` : '',
      rlaNotBinding.length ? `${listNames(rlaNotBinding)} (not listed as able to change the result)` : '',
    ].filter(Boolean);
    const notes = [
      rlaParts.length ? `A risk-limiting audit compares as many paper ballots with the count as it takes to be confident in the winner. States with one in ${yr}: ${rlaParts.join('; ')}.` : '',
      paInRla ? 'In Pennsylvania, a state directive asks for it, not a law.' : '',
      noLawAbbrs.length ? `No law about a check in ${yr}: ${listNames(noLawAbbrs)}.` : '',
      laInNone && boolVal(lawByState.get('LA')?.audit_statute_required_flag) === true
        ? 'Louisiana’s 2022 audit law starts only once the state buys a new voting system.' : '',
      updatedAfterAbbrs.length > 0
        ? `${endSentence(`Verified Voting has changed its pages on ${countStates(updatedAfterAbbrs)} since ${yr}`)} The linked table has the newer summaries.` : '',
      'The totals at the top of the page count every state whose law mentions a check, even an optional one. Here, each state is in one group only.',
      'This is not legal advice.',
    ].filter(Boolean);
    return {
      id: 'post-election-audit-laws',
      eyebrow: `Verified Voting, ${yr}`,
      heading: 'Which states require a check after the election?',
      text: `After an election, many states compare some paper ballots with the machines’ count. Verified Voting, a nonprofit, puts ${countStates(allStates)} in groups by their main check in ${yr}. The check can change the official result in ${countStates(bindingStates)}`.replace(/\.?$/, '.'),
      bars,
      note: notes.join(' '),
      link: auditLawsLink(store),
    };
  }

  // Fallback when mart-5 lacks category codes: report non-collapsed, overlapping statutory flags.
  if (scopedLaws.length === 0) return null;
  const pickFlag = (col: string, match: boolean) =>
    scopedLaws.filter((r) => boolVal(r[col]) === match).map((r) => str(r.State_Abbr).toUpperCase());
  const bars = [
    { label: 'Statute requires a post-election audit', abbrs: pickFlag('audit_statute_required_flag', true) },
    { label: 'Traditional audit noted', abbrs: pickFlag('traditional_audit_flag', true) },
    { label: 'Risk-limiting audit authorized or required', abbrs: pickFlag('rla_authorized_or_required_flag', true) },
    { label: 'No statutory audit requirement recorded', abbrs: pickFlag('audit_statute_required_flag', false) },
  ].filter((b) => b.abbrs.length > 0).map((b) => ({ label: b.label, value: b.abbrs.length, formatted: countStates(b.abbrs) }));
  if (bars.length === 0) return null;
  return {
    id: 'post-election-audit-laws',
    eyebrow: 'Verified Voting statute summaries',
    heading: 'Which states require a check after the election?',
    text: `Statutory audit flags across ${countStates(scopedLaws.map((r) => str(r.State_Abbr).toUpperCase()))}. Flags overlap where a state lists more than one audit type.`,
    bars,
    note: 'Because these flags overlap, bar counts do not add up to the total number of states. This is not legal advice.',
    link: auditLawsLink(store),
  };
}

function formatVariance(row?: Row): { cell: PanelCell; kind: 'manifest' | 'tally' | 'margin' | 'combined' | 'none' } {
  const parts: Array<{ kind: 'manifest' | 'tally' | 'margin'; says: string; value: number }> = [
    { kind: 'manifest' as const, unit: 'ballot', after: '', value: cleanNumeric(row?.state_rla_manifest_abs_variance) },
    { kind: 'tally' as const, unit: 'vote', after: '', value: cleanNumeric(row?.state_rla_tally_abs_variance) },
    { kind: 'margin' as const, unit: 'vote', after: ' in the winning margin', value: cleanNumeric(row?.state_rla_margin_abs_variance) },
  ].flatMap(({ kind, unit, after, value }) => (value === null ? [] : [{ kind, says: `${value === 0 ? 'None' : countOf(value, unit)}${after}`, value }]));
  if (parts.length === 1) return { cell: { text: parts[0]!.says, sort: parts[0]!.value }, kind: parts[0]!.kind };
  if (parts.length > 1) {
    const found = parts.filter((p) => p.value > 0);
    return { cell: found.length === 0 ? { text: 'None', sort: 0 } : { text: found.map((p) => p.says).join('; ') }, kind: 'combined' };
  }
  const combined = cleanNumeric(row?.state_rla_total_abs_variance);
  if (combined !== null) return { cell: { text: combined === 0 ? 'None' : n(combined), sort: combined }, kind: 'combined' };
  return { cell: { text: NOT_HERE, missing: true as const }, kind: 'none' };
}

function formatChecksCell(row?: Row): PanelCell {
  const contests = cleanNumeric(row?.state_rla_contests_audited);
  const batches = cleanNumeric(row?.state_rla_batches_or_precincts_audited);
  const pdfs = cleanNumeric(row?.silver_official_audit_pdf_count);
  const parts = [
    contests !== null ? countOf(contests, 'contest') : '',
    batches !== null ? countOf(batches, 'batch or precinct', 'batches or precincts') : '',
    pdfs !== null && pdfs > 0 ? `${countOf(pdfs, 'official report')} in our archive` : '',
  ].filter(Boolean);
  return parts.length > 0 ? { text: parts.join(', ') } : { text: NOT_HERE, missing: true as const };
}

function buildExecutionAndPaperlessPanel(store: CoreStore): DataPanel | null {
  const yr = store.equipmentYear;
  const dre = buildDreAuditSummary(store);
  const dreByState = new Map(dre.allRows.map((r) => [r.stateAbbr, r]));
  const interesting = new Set(dre.allRows.filter((r) => r.verifiedStandalone > 0 || r.eavsOnly > 0).map((r) => r.stateAbbr));
  for (const [key, row] of store.mart5ByStateYear) {
    if (!key.startsWith(`${yr}:`)) continue;
    const abbr = key.slice(String(yr).length + 1).toUpperCase();
    if (!is50StateOrDc(store, abbr)) continue;
    if (
      boolVal(row.has_state_rla_audit_data) === true ||
      cleanNumeric(row.state_rla_contests_audited) !== null ||
      cleanNumeric(row.state_rla_batches_or_precincts_audited) !== null ||
      (cleanNumeric(row.silver_official_audit_pdf_count) ?? 0) > 0
    ) interesting.add(abbr);
  }
  if (interesting.size === 0) return null;

  const entries = [...interesting].map((abbr) => {
    const m = store.mart5ByStateYear.get(`${yr}:${abbr}`);
    const d = dreByState.get(abbr);
    return {
      abbr, m, category: exactAuditCategory(m), variance: formatVariance(m),
      standalone: d?.verifiedStandalone ?? 0, forAll: d?.forAllVoters ?? 0, eavsOnly: d?.eavsOnly ?? 0,
      contests: cleanNumeric(m?.state_rla_contests_audited) ?? 0,
      batches: cleanNumeric(m?.state_rla_batches_or_precincts_audited) ?? 0,
      pdfs: cleanNumeric(m?.silver_official_audit_pdf_count) ?? 0,
    };
  }).sort((a, b) =>
    b.forAll - a.forAll || b.standalone - a.standalone || b.eavsOnly - a.eavsOnly || b.batches - a.batches ||
    b.contests - a.contests || b.pdfs - a.pdfs || byName(store)(a.abbr, b.abbr),
  );
  // Omit numeric sort when non-zero differences mix ballot-count, vote-count, and margin units.
  const mixedUnits = new Set(entries.map((e) => e.variance.kind).filter((k) => k !== 'none')).size > 1;
  const hybridDesc = [...dre.hybridStates]
    .sort((a, b) => b.verifiedHybrid - a.verifiedHybrid || byName(store)(a.stateAbbr, b.stateAbbr))
    .map((s) => `${s.stateName} (${n(s.verifiedHybrid)} ${s.verifiedHybrid === 1 ? 'office' : 'offices'})`);
  const notes = [
    'Other states check their counts too, but we don’t have their results. “Not in our tables” doesn’t mean that nobody checked.',
    mixedUnits ? 'The differences measure different things, so don’t compare the states with each other.' : '',
    hybridDesc.length ? `Not counted here: ${joinWords(hybridDesc)}, where voters mark paper ballots and a part of the scanner takes votes without paper, for voters with a disability.` : '',
  ].filter(Boolean);
  const paperlessSummary = dre.forAllTotal > 0
    ? `In ${yr}, voting in person left no paper record in ${countOf(dre.forAllTotal, 'election office')} of ${joinWords(dre.forAllStates.map((s) => s.stateName).sort())}.`
    : `In ${yr}, no state relied on machines that leave no paper record.`;
  const withResults = entries.filter((e) => e.variance.kind !== 'none' || e.contests > 0 || e.batches > 0 || e.pdfs > 0).map((e) => nameOf(store, e.abbr));

  return {
    id: 'audit-checks-and-paperless',
    eyebrow: `State audit records and Verified Voting, ${yr}`,
    heading: 'Where were counts checked, and where is there no paper record?',
    text: `${paperlessSummary}${withResults.length ? ` The table also has the states whose checks of the ${yr} count are in our data: ${joinWords(withResults.sort())}.` : ''}`,
    table: {
      columns: ['State', 'Main kind of check', 'Offices with no paper record', 'What was checked', 'Differences found'],
      rows: entries.map((e) => {
        const paperlessCell: PanelCell = e.standalone > 0
          ? { text: `${n(e.forAll)}${e.standalone > e.forAll ? `, and ${n(e.standalone - e.forAll)} only for voters with a disability` : ''}${e.eavsOnly > 0 ? ` (${n(e.eavsOnly)} more only in the federal survey)` : ''}`, sort: e.forAll }
          : e.eavsOnly > 0 ? { text: `0 in Verified Voting (${n(e.eavsOnly)} only in the federal survey)`, sort: 0 } : { text: '0', sort: 0 };
        const diffCell: PanelCell = mixedUnits && !('missing' in e.variance.cell) && e.variance.cell.sort !== 0
          ? { text: e.variance.cell.text } : e.variance.cell;
        return [
          { text: nameOf(store, e.abbr), to: statePath(e.abbr) },
          e.category ? { text: `${plainCategory(e.category)}${bindingSuffix(e.m, e.category)}` } : { text: 'Not recorded', missing: true as const },
          paperlessCell,
          formatChecksCell(e.m),
          diffCell,
        ];
      }),
    },
    note: notes.join(' '),
    link: { label: 'Open state audits and equipment table', to: '/data/mart-5-tech-audits-certification' },
  };
}

function reportsCheckedCell(scope: string, count: number): PanelCell {
  if (scope === 'county') return { text: countOf(count, 'county', 'counties'), sort: count };
  if (scope === 'jurisdiction') return { text: countOf(count, 'jurisdiction'), sort: count };
  return { text: 'Statewide', sort: count };
}

const GA_COUNTY_COUNT = 159;
const GA_COMPLETE_SHARE = 0.95;

interface GaScopeAgg {
  contest: string;
  scope: string;
  places: Set<string>;
  batches: number;
  original: number;
  audit: number;
  absDiff: number;
  netDiff: number;
  allNet: boolean;
  ballotsOrig: number;
  hasBallotsOrig: boolean;
}

function isCompleteSubScope(sub: GaScopeAgg, statewide: GaScopeAgg): boolean {
  if (sub.places.size < GA_COUNTY_COUNT) return false;
  if (statewide.original > 0 && sub.original < statewide.original * GA_COMPLETE_SHARE) return false;
  if (statewide.hasBallotsOrig && sub.hasBallotsOrig && statewide.ballotsOrig > 0 && sub.ballotsOrig < statewide.ballotsOrig * GA_COMPLETE_SHARE) {
    return false;
  }
  if (statewide.batches > 0 && sub.batches > 0 && sub.batches < statewide.batches * GA_COMPLETE_SHARE) return false;
  return true;
}

function buildGaRlaPanel(gaRows: Row[]): DataPanel | null {
  const valid = gaRows.filter((r) => {
    if (str(r.State_Abbr).toUpperCase() !== 'GA' || cleanNumeric(r.Year) === null) return false;
    if (str(r.contest_name).length === 0 || !(str(r.report_scope).toLowerCase() in SCOPE_RANK)) return false;
    const orig = cleanNumeric(r.sum_original);
    const audit = cleanNumeric(r.sum_audit);
    const absDiff = cleanNumeric(r.abs_diff);
    if (orig === null || audit === null || absDiff === null) return false;
    const net = cleanNumeric(r.net_diff, { allowNegative: true });
    if (net !== null && absDiff < Math.abs(net)) return false;
    if (absDiff < Math.abs(audit - orig)) return false;
    return true;
  });
  if (valid.length === 0) return null;
  const latestYear = Math.max(...valid.map((r) => cleanNumeric(r.Year)!));
  const yearRows = valid.filter((r) => cleanNumeric(r.Year) === latestYear);
  const byContestScope = new Map<string, Map<string, GaScopeAgg>>();
  let hasBallotsCast = false;
  for (const r of yearRows) {
    const [contest, scope] = [str(r.contest_name), str(r.report_scope).toLowerCase()];
    const scopes = byContestScope.get(contest) ?? new Map<string, GaScopeAgg>();
    const agg = scopes.get(scope) ?? {
      contest, scope, places: new Set<string>(), batches: 0,
      original: 0, audit: 0, absDiff: 0, netDiff: 0, allNet: true, ballotsOrig: 0, hasBallotsOrig: false,
    };
    const placeKey = str(r.county_fips_2022) || str(r.geo_code);
    if (placeKey) agg.places.add(placeKey);
    agg.batches += cleanNumeric(r.n_batches) ?? 0;
    agg.original += cleanNumeric(r.sum_original) ?? 0;
    agg.audit += cleanNumeric(r.sum_audit) ?? 0;
    agg.absDiff += cleanNumeric(r.abs_diff) ?? 0;
    const net = cleanNumeric(r.net_diff, { allowNegative: true });
    if (net === null) agg.allNet = false;
    else agg.netDiff += net;
    const ballotsOrig = cleanNumeric(r.ballots_cast_original);
    if (ballotsOrig !== null) {
      agg.ballotsOrig += ballotsOrig;
      agg.hasBallotsOrig = true;
      hasBallotsCast = true;
    } else if (cleanNumeric(r.ballots_cast_audit) !== null) {
      hasBallotsCast = true;
    }
    scopes.set(scope, agg);
    byContestScope.set(contest, scopes);
  }
  // Prefer complete county/jurisdiction reports over statewide; fall back to statewide when sub-scope is partial.
  const contests = [...byContestScope.values()]
    .map((scopes) => {
      const statewide = scopes.get('statewide');
      const finer = [scopes.get('county'), scopes.get('jurisdiction')].filter((s): s is GaScopeAgg => s !== undefined);
      if (statewide) {
        return finer.find((sub) => isCompleteSubScope(sub, statewide)) ?? statewide;
      }
      return finer[0]!;
    })
    .sort((a, b) => b.original - a.original || a.contest.localeCompare(b.contest));
  if (contests.length === 0) return null;
  const shown = contests.slice(0, MAX_ROWS);
  const agreed = contests.filter((c) => c.absDiff === 0).length;
  const notes = [
    'Each contest is counted at one reporting level (complete county reports when all 159 counties are present, otherwise statewide or jurisdiction) so no votes are counted twice.',
    hasBallotsCast ? 'Ballots-cast counts are kept separate from candidate vote totals.' : '',
    contests.length > MAX_ROWS ? `Showing the ${MAX_ROWS} largest contests by original votes. Open the full table for all ${n(contests.length)}.` : '',
  ].filter(Boolean);
  return {
    id: 'ga-rla-audit-summary',
    eyebrow: `Georgia Secretary of State, ${latestYear}`,
    heading: 'What did Georgia’s post-election audit comparisons find?',
    text: `${countOf(contests.length, 'contest')} audited in ${latestYear}: ${agreed === contests.length ? 'checks agree on every contest' : `checks agree on ${agreed} of ${contests.length}`}.`,
    table: {
      columns: ['Contest', 'Reports checked', 'Original votes', 'Audit votes', 'Total difference', 'Net change'],
      rows: shown.map((c) => [
        { text: c.contest },
        reportsCheckedCell(c.scope, c.places.size),
        { text: n(c.original), sort: c.original },
        { text: n(c.audit), sort: c.audit },
        { text: c.absDiff === 0 ? '0 — Checks agree' : n(c.absDiff), sort: c.absDiff },
        c.allNet ? { text: formatSigned(c.netDiff), sort: c.netDiff } : { text: 'Not recorded', missing: true as const },
      ]),
    },
    note: notes.join(' '),
    link: { label: 'Open Georgia audit comparison table', to: '/data/silver-ga-rla-audit-summary' },
  };
}

function loadIfPresent(
  store: CoreStore,
  loadOptional: OptionalPanelLoader,
  alias: string,
  columns: readonly string[],
  options?: LoadParquetOptions,
): Promise<Row[]> {
  if (loadOptional === loadOptionalParquetTable && !store.catalog?.tableMap?.has(alias)) {
    return Promise.resolve([]);
  }
  return loadOptional(alias, [...columns], options);
}

/** Builds `/topics/machines` audit-law, paperless-intersection, and optional Georgia RLA panels. */
export async function auditabilityPanels(
  store: CoreStore,
  loadOptional: OptionalPanelLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const [lawRows, gaRows] = await Promise.all([
    loadIfPresent(store, loadOptional, 'verified-voting-audit-recount-laws', AUDIT_LAWS_COLUMNS, {
      optionalColumns: [...AUDIT_LAWS_OPTIONAL_COLUMNS],
    }),
    loadIfPresent(store, loadOptional, 'silver-ga-rla-audit-summary', GA_RLA_COLUMNS),
  ]);
  const gaPanel = buildGaRlaPanel(gaRows);
  return [buildAuditLawsPanel(store, lawRows), buildExecutionAndPaperlessPanel(store), gaPanel]
    .filter((p): p is DataPanel => p !== null);
}
