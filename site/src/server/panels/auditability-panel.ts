/**
 * Post-election audit laws, real check outcomes (including optional Georgia contest-level RLA
 * summaries), and paperless-equipment intersections for `/topics/machines`.
 * Reuses `buildDreAuditSummary` and `store.mart5ByStateYear`; external reads use `loadOptional` DI.
 */
import { boolVal, cleanNumeric, str } from '../analytics.js';
import { buildDreAuditSummary, is50StateOrDc, type CoreStore } from '../core-store.js';
import { countOf, countStates, joinWords } from '../narrative.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { DataPanel } from '../types.js';

type Row = Record<string, unknown>;
type PanelCell = NonNullable<DataPanel['table']>['rows'][number][number];
export type OptionalPanelLoader = (tableName: string, columns?: string[]) => Promise<Row[]>;

export const AUDIT_LAWS_COLUMNS = [
  'State_Abbr', 'audit_statute_required_flag', 'rla_authorized_or_required_flag',
  'traditional_audit_flag', 'audit_binding_flag', 'audit_law_modified_date',
] as const;
export const GA_RLA_COLUMNS = [
  'Year', 'State_Abbr', 'geo_code', 'county_fips_2022', 'report_scope', 'contest_name',
  'n_batches', 'sum_original', 'sum_audit', 'abs_diff', 'net_diff',
  'ballots_cast_original', 'ballots_cast_audit',
] as const;

const EXACT_AUDIT_CODE_LABELS: Readonly<Record<string, string>> = {
  APEA: 'Post-Election Audit',
  ARLA: 'Risk-Limiting Audit',
  AODP: 'Optional, Discretionary, or Partial',
  ANON: 'No Post-Election Audit Law',
};
const SCOPE_RANK: Readonly<Record<string, number>> = { county: 1, jurisdiction: 2, statewide: 3 };
const endSentence = (s: string) => (s.endsWith('.') ? s : `${s}.`);
const n = (v: number) => Math.round(v).toLocaleString('en-US');
const statePath = (abbr: string) => `/places/${abbr.toLowerCase()}`;
const nameOf = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;
const byName = (store: CoreStore) => (a: string, b: string) => nameOf(store, a).localeCompare(nameOf(store, b));

function exactAuditCategory(row?: Row): string | null {
  return str(row?.vv_audit_main_text) || EXACT_AUDIT_CODE_LABELS[str(row?.vv_audit_main_code).toUpperCase()] || null;
}

function bindingSuffix(row?: Row, category?: string | null): string {
  if (category === 'No Post-Election Audit Law') return '';
  const binding = boolVal(row?.vv_audit_is_binding);
  return binding === null ? '' : binding ? ' (binding)' : ' (not binding)';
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
      .map(([label, abbrs]) => ({ label, value: abbrs.length, formatted: countStates(abbrs) }))
      .sort((a, b) => b.value - a.value || a.label.localeCompare(b.label));
    const listNames = (abbrs: string[]) => joinWords(abbrs.sort(byName(store)).map((a) => nameOf(store, a)));
    const noLawAbbrs = buckets.get('No Post-Election Audit Law') ?? [];
    const updatedAfter = scopedLaws.filter((r) => /^\d{4}-\d{2}-\d{2}$/.test(str(r.audit_law_modified_date)) && str(r.audit_law_modified_date) > `${yr}-12-31`).length;
    const rlaParts = [
      rlaBinding.length ? `${listNames(rlaBinding)} (binding)` : '',
      rlaNotBinding.length ? `${listNames(rlaNotBinding)} (not binding)` : '',
    ].filter(Boolean);
    const notes = [
      rlaParts.length ? `Risk-limiting audit states in ${yr}: ${rlaParts.join('; ')}.` : '',
      paInRla ? 'Pennsylvania’s risk-limiting audit runs under a state directive rather than a statute.' : '',
      noLawAbbrs.length ? `No post-election audit law in ${yr}: ${listNames(noLawAbbrs)}.` : '',
      laInNone && boolVal(lawByState.get('LA')?.audit_statute_required_flag) === true
        ? 'Louisiana’s 2022 audit law starts only once the state buys a new voting system.' : '',
      updatedAfter > 0
        ? `Verified Voting updated ${countOf(updatedAfter, 'state page')} after ${yr}. Later summaries appear in the linked table.` : '',
      'This is not legal advice.',
    ].filter(Boolean);
    return {
      id: 'post-election-audit-laws',
      eyebrow: `Verified Voting, ${yr}`,
      heading: 'Which states require a check after the election?',
      text: `${endSentence(`Exact Verified Voting categories for each state’s main post-election check in ${yr}, across ${countStates(allStates)}`)} ${endSentence(`Results are binding in ${countStates(bindingStates)}`)}`,
      bars,
      note: notes.join(' '),
      link: { label: 'Open state audit and recount laws', to: '/data/verified-voting-audit-recount-laws' },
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
    link: { label: 'Open state audit and recount laws', to: '/data/verified-voting-audit-recount-laws' },
  };
}

function formatVariance(row?: Row): { cell: PanelCell; kind: 'manifest' | 'tally' | 'margin' | 'combined' | 'none' } {
  const parts: Array<{ kind: 'manifest' | 'tally' | 'margin'; label: string; value: number }> = [
    { kind: 'manifest' as const, label: 'Ballot-count check', value: cleanNumeric(row?.state_rla_manifest_abs_variance) },
    { kind: 'tally' as const, label: 'Vote-count check', value: cleanNumeric(row?.state_rla_tally_abs_variance) },
    { kind: 'margin' as const, label: 'Margin check', value: cleanNumeric(row?.state_rla_margin_abs_variance) },
  ].flatMap((p) => (p.value === null ? [] : [{ ...p, value: p.value }]));
  if (parts.length === 1) {
    const only = parts[0]!;
    return { cell: { text: `${only.label}: ${only.value === 0 ? '0 — Checks agree' : n(only.value)}`, sort: only.value }, kind: only.kind };
  }
  if (parts.length > 1) {
    const allZero = parts.every((p) => p.value === 0);
    const text = `${parts.map((p) => `${p.label}: ${n(p.value)}`).join('; ')}${allZero ? ' — Checks agree' : ''}`;
    return { cell: allZero ? { text, sort: 0 } : { text }, kind: 'combined' };
  }
  const combined = cleanNumeric(row?.state_rla_total_abs_variance);
  if (combined !== null) {
    return { cell: { text: `Combined check: ${combined === 0 ? '0 — Checks agree' : n(combined)}`, sort: combined }, kind: 'combined' };
  }
  return { cell: { text: 'Not published', missing: true as const }, kind: 'none' };
}

function formatChecksSummary(row?: Row): string {
  const contests = cleanNumeric(row?.state_rla_contests_audited);
  const batches = cleanNumeric(row?.state_rla_batches_or_precincts_audited);
  const pdfs = cleanNumeric(row?.silver_official_audit_pdf_count);
  const parts = [
    contests !== null ? countOf(contests, 'contest') : '',
    batches !== null ? countOf(batches, 'batch or precinct', 'batches or precincts') : '',
    pdfs !== null && pdfs > 0 ? `${countOf(pdfs, 'official report')} archived` : '',
  ].filter(Boolean);
  return parts.length > 0 ? parts.join(', ') : 'None in this release';
}

function buildExecutionAndPaperlessPanel(store: CoreStore, hasGaSummary: boolean): DataPanel | null {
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
      standalone: d?.verifiedStandalone ?? 0, eavsOnly: d?.eavsOnly ?? 0,
      contests: cleanNumeric(m?.state_rla_contests_audited) ?? 0,
      batches: cleanNumeric(m?.state_rla_batches_or_precincts_audited) ?? 0,
      pdfs: cleanNumeric(m?.silver_official_audit_pdf_count) ?? 0,
    };
  }).sort((a, b) =>
    b.standalone - a.standalone || b.eavsOnly - a.eavsOnly || b.batches - a.batches ||
    b.contests - a.contests || b.pdfs - a.pdfs || byName(store)(a.abbr, b.abbr),
  );
  // Omit numeric sort when non-zero differences mix ballot-count, vote-count, and margin units.
  const mixedUnits = new Set(entries.map((e) => e.variance.kind).filter((k) => k !== 'none')).size > 1;
  const hybridDesc = [...dre.hybridStates]
    .sort((a, b) => b.verifiedHybrid - a.verifiedHybrid || byName(store)(a.stateAbbr, b.stateAbbr))
    .map((s) => `${s.stateName} (${n(s.verifiedHybrid)} ${s.verifiedHybrid === 1 ? 'office' : 'offices'})`);
  const notes = [
    hybridDesc.length ? `Kept separate: ${joinWords(hybridDesc)} ${dre.hybridStates.length === 1 ? 'keeps' : 'keep'} a paperless machine for accessibility alongside paper ballots.` : '',
    mixedUnits ? 'Ballot-count, vote-count and margin differences measure different things, so compare each state on its own.' : '',
    hasGaSummary ? '' : 'Georgia’s contest-level risk-limiting audit table is not in this data release yet.',
    'Missing counts mean no structured check result is in this release, not zero difference.',
  ].filter(Boolean);
  const paperlessSummary = dre.standaloneTotal > 0
    ? `${countOf(dre.standaloneTotal, 'office')} in ${joinWords(dre.standaloneStates.map((s) => s.stateName).sort())} used primary machines with no paper record in ${yr}.`
    : `No state relied on primary machines with no paper record in ${yr}.`;

  return {
    id: 'audit-checks-and-paperless',
    eyebrow: `State audit records and Verified Voting, ${yr}`,
    heading: 'Where were counts checked, and where is there no paper record?',
    text: `${paperlessSummary} Shown alongside the states with published ${yr} check counts or archived check reports.`,
    table: {
      columns: ['State', 'Main audit rule', 'Primary offices with no paper', 'Checks published', 'Difference'],
      rows: entries.map((e) => {
        const paperlessCell: PanelCell = e.standalone > 0
          ? { text: `${n(e.standalone)}${e.eavsOnly > 0 ? ` (${n(e.eavsOnly)} more in federal survey only)` : ''}`, sort: e.standalone }
          : e.eavsOnly > 0 ? { text: `0 in list (${n(e.eavsOnly)} in federal survey only)`, sort: 0 } : { text: '0', sort: 0 };
        const diffCell: PanelCell = mixedUnits && !('missing' in e.variance.cell) && e.variance.cell.sort !== 0
          ? { text: e.variance.cell.text } : e.variance.cell;
        return [
          { text: nameOf(store, e.abbr), to: statePath(e.abbr) },
          e.category ? { text: `${e.category}${bindingSuffix(e.m, e.category)}` } : { text: 'Not recorded', missing: true as const },
          paperlessCell,
          { text: formatChecksSummary(e.m) },
          diffCell,
        ];
      }),
    },
    note: notes.join(' '),
    link: { label: 'Open state audits and equipment table', to: '/data/mart-5-tech-audits-certification' },
  };
}

function buildGaRlaPanel(gaRows: Row[]): DataPanel | null {
  const valid = gaRows.filter((r) =>
    str(r.State_Abbr).toUpperCase() === 'GA' && cleanNumeric(r.Year) !== null &&
    str(r.contest_name).length > 0 && str(r.report_scope).toLowerCase() in SCOPE_RANK &&
    cleanNumeric(r.sum_original) !== null && cleanNumeric(r.sum_audit) !== null && cleanNumeric(r.abs_diff) !== null,
  );
  if (valid.length === 0) return null;
  const latestYear = Math.max(...valid.map((r) => cleanNumeric(r.Year)!));
  const yearRows = valid.filter((r) => cleanNumeric(r.Year) === latestYear);
  // Pick one disjoint scope per contest (county > jurisdiction > statewide) so rows never double-count.
  const bestScope = new Map<string, string>();
  for (const r of yearRows) {
    const [contest, scope] = [str(r.contest_name), str(r.report_scope).toLowerCase()];
    const cur = bestScope.get(contest);
    if (!cur || SCOPE_RANK[scope]! < SCOPE_RANK[cur]!) bestScope.set(contest, scope);
  }
  const byContest = new Map<string, { contest: string; scope: string; places: Set<string>; batches: number; original: number; audit: number; absDiff: number; netDiff: number; hasNet: boolean }>();
  let hasBallotsCast = false;
  for (const r of yearRows) {
    const [contest, scope] = [str(r.contest_name), str(r.report_scope).toLowerCase()];
    if (scope !== bestScope.get(contest)) continue;
    const agg = byContest.get(contest) ?? { contest, scope, places: new Set<string>(), batches: 0, original: 0, audit: 0, absDiff: 0, netDiff: 0, hasNet: false };
    const placeKey = str(r.county_fips_2022) || str(r.geo_code);
    if (placeKey) agg.places.add(placeKey);
    agg.batches += cleanNumeric(r.n_batches) ?? 0;
    agg.original += cleanNumeric(r.sum_original) ?? 0;
    agg.audit += cleanNumeric(r.sum_audit) ?? 0;
    agg.absDiff += cleanNumeric(r.abs_diff) ?? 0;
    const net = cleanNumeric(r.net_diff, { allowNegative: true });
    if (net !== null) { agg.netDiff += net; agg.hasNet = true; }
    if (cleanNumeric(r.ballots_cast_original) !== null || cleanNumeric(r.ballots_cast_audit) !== null) hasBallotsCast = true;
    byContest.set(contest, agg);
  }
  const contests = [...byContest.values()].sort((a, b) => b.original - a.original || a.contest.localeCompare(b.contest));
  if (contests.length === 0) return null;
  const agreed = contests.filter((c) => c.absDiff === 0).length;
  return {
    id: 'ga-rla-audit-summary',
    eyebrow: `Georgia Secretary of State, ${latestYear}`,
    heading: 'What did Georgia’s risk-limiting audit find?',
    text: `${countOf(contests.length, 'contest')} audited in ${latestYear}: ${agreed === contests.length ? 'checks agree on every contest' : `checks agree on ${agreed} of ${contests.length}`}.`,
    table: {
      columns: ['Contest', 'Grain', 'Counties / reports', 'Original votes', 'Audit votes', 'Total diff', 'Net diff', 'Result'],
      rows: contests.map((c) => [
        { text: c.contest }, { text: c.scope },
        { text: n(c.places.size), sort: c.places.size },
        { text: n(c.original), sort: c.original },
        { text: n(c.audit), sort: c.audit },
        { text: n(c.absDiff), sort: c.absDiff },
        c.hasNet ? { text: n(c.netDiff), sort: c.netDiff } : { text: 'Not recorded', missing: true as const },
        { text: c.absDiff === 0 ? 'Checks agree' : `${n(c.absDiff)} vote difference` },
      ]),
    },
    note: `Each contest uses one grain (county preferred over jurisdiction or statewide) so rows are never added twice.${hasBallotsCast ? ' Ballots-cast counts are kept separate from candidate vote totals.' : ''}`,
    link: { label: 'Open Georgia audit comparison table', to: '/data/silver-ga-rla-audit-summary' },
  };
}

function loadIfPresent(
  store: CoreStore,
  loadOptional: OptionalPanelLoader,
  alias: string,
  columns: readonly string[],
): Promise<Row[]> {
  if (loadOptional === loadOptionalParquetTable && !store.catalog?.tableMap?.has(alias)) {
    return Promise.resolve([]);
  }
  return loadOptional(alias, [...columns]);
}

/** Builds `/topics/machines` audit-law, paperless-intersection, and optional Georgia RLA panels. */
export async function auditabilityPanels(
  store: CoreStore,
  loadOptional: OptionalPanelLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const [lawRows, gaRows] = await Promise.all([
    loadIfPresent(store, loadOptional, 'verified-voting-audit-recount-laws', AUDIT_LAWS_COLUMNS),
    loadIfPresent(store, loadOptional, 'silver-ga-rla-audit-summary', GA_RLA_COLUMNS),
  ]);
  const gaPanel = buildGaRlaPanel(gaRows);
  return [buildAuditLawsPanel(store, lawRows), buildExecutionAndPaperlessPanel(store, gaPanel !== null), gaPanel]
    .filter((p): p is DataPanel => p !== null);
}
