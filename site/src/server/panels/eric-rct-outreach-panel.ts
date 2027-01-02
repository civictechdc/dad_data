/**
 * Story 12 panels for `/topics/voter-rolls`: randomized-trial evidence on ERIC's
 * Eligible-But-Unregistered (EBU) mailing outreach (`mcdonald-eric-ebu-rct-summary`)
 * plus researcher-attributed county context (`dataverse-ritter-tolbert-cea-index`).
 */
import { percent } from '../../percent.js';
import { countyPath, statePath } from '../../places.js';
import { cleanNumeric, computeQuantiles } from '../analytics.js';
import { boolVal, is50StateOrDc, str, type CoreStore } from '../core-store.js';
import { countStates, joinWords } from '../narrative.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { DataPanel } from '../types.js';

type Row = Record<string, unknown>;
type TableCell = NonNullable<DataPanel['table']>['rows'][number][number];
export type OptionalTableLoader = (tableName: string, columns?: string[]) => Promise<Row[]>;

export const RCT_TABLE = 'mcdonald-eric-ebu-rct-summary';
export const CEA_TABLE = 'dataverse-ritter-tolbert-cea-index';
export const RCT_DOI_URL = 'https://doi.org/10.7910/DVN/YDQ7WH';
export const CEA_DOI_URL = 'https://doi.org/10.7910/DVN/FLWCVT';

export const RCT_COLUMNS = [
  'State_Abbr', 'stratum_name', 'treatment_arm', 'eligible_n', 'registered_n', 'turnout_n',
  'turnout_among_registered_denom_n', 'dem_registered_n', 'rep_registered_n', 'is_k11_suppressed',
] as const;

export const CEA_COLUMNS = ['Year', 'State_Abbr', 'eric_score', 'cea'] as const;

const Z_95 = 1.959963984540054;
const MAX_DISPLAY_YEARS = 4;
const STATEWIDE_STRATA = new Set(['statewide', 'all_pa']);
const STRATUM_ORDER: Record<string, number> = {
  'NV:statewide': 0, 'PA:all_pa': 1, 'PA:philly': 2, 'PA:lehigh': 3, 'PA:berks': 4, 'PA:restofstate': 5,
};
const STRATUM_LABELS: Record<string, string> = {
  'NV:statewide': 'Nevada (statewide)',
  'PA:all_pa': 'Pennsylvania (whole state)',
  'PA:philly': 'Philadelphia',
  'PA:lehigh': 'Lehigh County',
  'PA:berks': 'Berks County',
  'PA:restofstate': 'Rest of Pennsylvania',
};
const STRATUM_COUNTY_FIPS: Record<string, string> = { 'PA:philly': '42101', 'PA:lehigh': '42077', 'PA:berks': '42011' };

interface RctArm {
  readonly stateAbbr: string;
  readonly stratum: string;
  readonly arm: 'treatment' | 'control';
  readonly eligible: number;
  readonly registered: number | null;
  readonly turnout: number | null;
  readonly turnoutRegDenom: number | null;
  readonly demReg: number | null;
  readonly repReg: number | null;
}

interface ProportionDiff {
  readonly p1: number;
  readonly p0: number;
  readonly diff: number;
  readonly ciLow: number;
  readonly ciHigh: number;
}

interface PairedStratum {
  readonly key: string;
  readonly stateAbbr: string;
  readonly stratum: string;
  readonly isTopLevel: boolean;
  readonly label: string;
  readonly treatment: RctArm;
  readonly control: RctArm;
  readonly totalEligible: number;
  readonly regDiff: ProportionDiff | null;
  readonly turnoutDiff: ProportionDiff | null;
  readonly repShareDiff: ProportionDiff | null;
}

interface CeaRow {
  readonly year: number;
  readonly stateAbbr: string;
  readonly ericFlag: 'eric' | 'blank' | 'other';
  readonly cea: number;
}

const fmtInt = (v: number) => Math.round(v).toLocaleString('en-US');
const stateName = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;
const missingCell: TableCell = { text: 'Not recorded', missing: true };

const cleanNonNegInt = (v: unknown): number | null => {
  const num = cleanNumeric(v);
  return num !== null && Number.isSafeInteger(num) && num >= 0 ? num : null;
};

const cleanCeaScore = (v: unknown): number | null => {
  const num = cleanNumeric(v);
  return num !== null && num >= 0 && num <= 100 ? num : null;
};

const distinctAbbrs = (rows: readonly CeaRow[], match: (r: CeaRow) => boolean): string[] =>
  [...new Set(rows.filter(match).map((r) => r.stateAbbr))];

/** Two-proportion difference (treatment minus control) with Wald 95% range. */
export function computeProportionDiff(
  k1: number | null, n1: number | null, k0: number | null, n0: number | null,
): ProportionDiff | null {
  if (
    k1 === null || n1 === null || k0 === null || n0 === null ||
    n1 <= 0 || n0 <= 0 || k1 < 0 || k0 < 0 || k1 > n1 || k0 > n0
  ) return null;
  const p1 = k1 / n1;
  const p0 = k0 / n0;
  const diff = p1 - p0;
  const se = Math.sqrt((p1 * (1 - p1)) / n1 + (p0 * (1 - p0)) / n0);
  return { p1, p0, diff, ciLow: diff - Z_95 * se, ciHigh: diff + Z_95 * se };
}

function fmtSignedPoints(ratioDiff: number): string {
  const pts = ratioDiff * 100;
  if (Math.abs(pts) < 0.05) return '0.0';
  return pts > 0 ? `+${pts.toFixed(1)}` : `\u2212${Math.abs(pts).toFixed(1)}`;
}

function fmtDiffCell(d: ProportionDiff | null): TableCell {
  if (!d) return missingCell;
  const range = `${fmtSignedPoints(d.ciLow)} to ${fmtSignedPoints(d.ciHigh)}`;
  return { text: `${percent(d.p1, 1)} vs. ${percent(d.p0, 1)} (${fmtSignedPoints(d.diff)} points, ${range})`, sort: d.diff };
}

function stratumLink(store: CoreStore, stateAbbr: string, stratum: string): string | undefined {
  if (STATEWIDE_STRATA.has(stratum)) return is50StateOrDc(store, stateAbbr) ? statePath(stateAbbr) : undefined;
  const fips = STRATUM_COUNTY_FIPS[`${stateAbbr}:${stratum}`];
  return fips && store.countiesByFips.has(fips) ? countyPath(stateAbbr, fips) : undefined;
}

function parseRctRows(store: CoreStore, rows: Row[]) {
  const byKey = new Map<string, { treatment?: RctArm; control?: RctArm }>();
  let suppressedRows = 0;

  for (const r of rows) {
    if (boolVal(r.is_k11_suppressed) === true) {
      suppressedRows += 1;
      continue;
    }
    const stateAbbr = str(r.State_Abbr).toUpperCase();
    const stratum = str(r.stratum_name).toLowerCase();
    const armRaw = str(r.treatment_arm).toLowerCase();
    const eligible = cleanNonNegInt(r.eligible_n);
    if (!stateAbbr || !stratum || (armRaw !== 'treatment' && armRaw !== 'control') || !eligible) continue;

    const arm: RctArm = {
      stateAbbr, stratum, arm: armRaw, eligible,
      registered: cleanNonNegInt(r.registered_n),
      turnout: cleanNonNegInt(r.turnout_n),
      turnoutRegDenom: cleanNonNegInt(r.turnout_among_registered_denom_n),
      demReg: cleanNonNegInt(r.dem_registered_n),
      repReg: cleanNonNegInt(r.rep_registered_n),
    };
    const key = `${stateAbbr}:${stratum}`;
    const pair = byKey.get(key) ?? {};
    pair[arm.arm] = arm;
    byKey.set(key, pair);
  }

  const paired: PairedStratum[] = [];
  for (const [key, { treatment: t, control: c }] of byKey) {
    if (!t || !c) continue;
    const tTwoParty = t.demReg !== null && t.repReg !== null ? t.demReg + t.repReg : null;
    const cTwoParty = c.demReg !== null && c.repReg !== null ? c.demReg + c.repReg : null;
    paired.push({
      key, stateAbbr: t.stateAbbr, stratum: t.stratum,
      isTopLevel: STATEWIDE_STRATA.has(t.stratum),
      label: STRATUM_LABELS[key] ?? `${stateName(store, t.stateAbbr)} (${t.stratum.replaceAll('_', ' ')})`,
      treatment: t, control: c, totalEligible: t.eligible + c.eligible,
      regDiff: computeProportionDiff(t.registered, t.eligible, c.registered, c.eligible),
      turnoutDiff: computeProportionDiff(t.turnout, t.eligible, c.turnout, c.eligible),
      repShareDiff: computeProportionDiff(t.repReg, tTwoParty, c.repReg, cTwoParty),
    });
  }
  paired.sort((a, b) => (STRATUM_ORDER[a.key] ?? 99) - (STRATUM_ORDER[b.key] ?? 99) || a.key.localeCompare(b.key));
  return { paired, suppressedRows };
}

function summarizeTopLevel(paired: PairedStratum[]): PairedStratum[] {
  const byState = new Map<string, PairedStratum[]>();
  for (const p of paired) byState.set(p.stateAbbr, [...(byState.get(p.stateAbbr) ?? []), p]);
  return [...byState.values()].flatMap((group) => {
    const statewide = group.filter((p) => p.isTopLevel);
    return statewide.length > 0 ? statewide : group;
  });
}

function buildRctPanel(store: CoreStore, rows: Row[]): DataPanel | null {
  const { paired, suppressedRows } = parseRctRows(store, rows);
  if (paired.length === 0) return null;

  const topLevel = summarizeTopLevel(paired);
  const totalStudied = topLevel.reduce((sum, p) => sum + p.totalEligible, 0);
  const totalTreated = topLevel.reduce((sum, p) => sum + p.treatment.eligible, 0);
  const mailedSharePct = totalStudied > 0 ? Math.round((totalTreated / totalStudied) * 100) : 0;
  const stateNames = [...new Set(topLevel.map((p) => stateName(store, p.stateAbbr)))];
  const regParts = topLevel
    .flatMap((p) => (p.regDiff ? [{ diff: p.regDiff.diff, name: stateName(store, p.stateAbbr) }] : []))
    .map((e, i) => `${fmtSignedPoints(e.diff)} ${i === 0 ? 'percentage points' : 'points'} in ${e.name}`);
  const toParts = topLevel.flatMap((p) =>
    p.turnoutDiff ? [`${fmtSignedPoints(p.turnoutDiff.diff)} points in ${stateName(store, p.stateAbbr)}`] : [],
  );
  const allPartyIntervalsCrossZero =
    topLevel.length > 0 &&
    topLevel.every((p) => p.repShareDiff !== null && p.repShareDiff.ciLow <= 0 && p.repShareDiff.ciHigh >= 0);

  const turnoutExceedsRegStates = [...new Set(
    paired
      .filter((p) => [p.treatment, p.control].some((a) =>
        a.registered !== null &&
        ((a.turnout !== null && a.turnout > a.registered) ||
          (a.turnoutRegDenom !== null && a.turnoutRegDenom > a.registered))))
      .map((p) => stateName(store, p.stateAbbr)),
  )];
  const hasPaSubstrata = paired.some((p) => p.key === 'PA:all_pa') && paired.some((p) => p.stateAbbr === 'PA' && !p.isTopLevel);

  const notes = [
    'This randomized controlled trial measures the mailing effect only in the studied states and 2016 election cycle; other states or later elections could differ.',
    hasPaSubstrata ? 'Philadelphia, Lehigh County, Berks County, and the rest of Pennsylvania are parts of Pennsylvania (whole state), not additional people.' : '',
    'The 95% ranges show the difference that could happen by chance alone from these group sizes.',
    turnoutExceedsRegStates.length > 0
      ? `In ${joinWords(turnoutExceedsRegStates)}, more people in the study group are counted as voting than as newly registering, because some were already registered or signed up on Election Day.`
      : '',
    suppressedRows > 0
      ? `${fmtInt(suppressedRows)} group ${suppressedRows === 1 ? 'row was' : 'rows were'} hidden because fewer than 11 people were in the group.`
      : 'Groups under 11 people are hidden when present.',
  ].filter(Boolean);

  return {
    id: 'eric-ebu-rct',
    eyebrow: 'Randomized controlled trial · 2016 field experiments',
    heading: 'Did ERIC mailings to unregistered people work?',
    text: [
      'The other half of the Electronic Registration Information Center (ERIC) sends mailings to people who can vote but are not registered.',
      `In 2016, ${joinWords(stateNames)} randomly mailed about ${mailedSharePct}% of ${fmtInt(totalStudied)} eligible people and held out the rest as a control group.`,
      regParts.length > 0 ? `People mailed registered more often: ${joinWords(regParts)}.` : '',
      toParts.length > 0 ? `Turnout among all studied people moved by ${joinWords(toParts)}.` : '',
      allPartyIntervalsCrossZero
        ? 'Among newly registered Democrats and Republicans, the 95% ranges for the party split cross zero in every studied state.'
        : 'See the table below for each group’s party-share difference and 95% range.',
    ].filter(Boolean).join(' '),
    table: {
      columns: [
        'Place', 'People studied (mailed / not)', 'Registered (mailed vs. not, 95% range)',
        'Voted of all studied (95% range)', 'Republican share of new major-party registrations (95% range)',
      ],
      rows: paired.map((p) => {
        const to = stratumLink(store, p.stateAbbr, p.stratum);
        return [
          { text: p.label, ...(to ? { to } : {}) },
          { text: `${fmtInt(p.treatment.eligible)} / ${fmtInt(p.control.eligible)}`, sort: p.totalEligible },
          fmtDiffCell(p.regDiff),
          fmtDiffCell(p.turnoutDiff),
          fmtDiffCell(p.repShareDiff),
        ];
      }),
    },
    note: notes.join(' '),
    link: { label: 'Open the trial summary table', to: `/data/${RCT_TABLE}` },
    source: { label: 'McDonald, Safarpour, Hanmer & Bryant (Harvard Dataverse)', href: RCT_DOI_URL },
  };
}

function buildRitterTolbertPanel(store: CoreStore, rows: Row[]): DataPanel | null {
  const valid: CeaRow[] = [];
  for (const r of rows) {
    const year = cleanNonNegInt(r.Year);
    const stateAbbr = str(r.State_Abbr).toUpperCase();
    const cea = cleanCeaScore(r.cea);
    if (!year || cea === null || !is50StateOrDc(store, stateAbbr)) continue;
    const rawFlag = r.eric_score;
    const ericFlag: CeaRow['ericFlag'] =
      cleanNumeric(rawFlag) === 1 ? 'eric' : rawFlag === null || rawFlag === undefined || rawFlag === '' ? 'blank' : 'other';
    valid.push({ year, stateAbbr, ericFlag, cea });
  }
  if (valid.length === 0) return null;

  const displayYears = [...new Set(valid.map((r) => r.year))].sort((a, b) => a - b).slice(-MAX_DISPLAY_YEARS);
  const firstYear = displayYears[0]!;
  const latestYear = displayYears.at(-1)!;
  const firstRows = valid.filter((r) => r.year === firstYear);
  const latestRows = valid.filter((r) => r.year === latestYear);
  const ericFirst = distinctAbbrs(firstRows, (r) => r.ericFlag === 'eric');
  const ericLatest = distinctAbbrs(latestRows, (r) => r.ericFlag === 'eric');
  const blankLatest = distinctAbbrs(latestRows, (r) => r.ericFlag === 'blank');
  const allLatest = distinctAbbrs(latestRows, () => true);

  const medianCell = (yr: number, match: (r: CeaRow) => boolean): TableCell => {
    const summary = computeQuantiles(valid.filter((r) => r.year === yr && match(r)).map((r) => r.cea));
    return summary ? { text: summary.median.toFixed(1), sort: summary.median } : missingCell;
  };
  const countCell = (match: (r: CeaRow) => boolean): TableCell => {
    const n = latestRows.filter(match).length;
    return n > 0 ? { text: fmtInt(n), sort: n } : missingCell;
  };

  const groups: Array<{ label: string; to?: string; match: (r: CeaRow) => boolean }> = [
    ...(valid.some((r) => r.stateAbbr === 'PA') ? [{ label: 'Pennsylvania', to: statePath('PA'), match: (r: CeaRow) => r.stateAbbr === 'PA' }] : []),
    ...(valid.some((r) => r.stateAbbr === 'NV') ? [{ label: 'Nevada', to: statePath('NV'), match: (r: CeaRow) => r.stateAbbr === 'NV' }] : []),
    { label: `In ERIC (${countStates(ericLatest)} in ${latestYear})`, match: (r) => r.ericFlag === 'eric' },
    { label: `Not flagged in ERIC (${countStates(blankLatest)} in ${latestYear})`, match: (r) => r.ericFlag === 'blank' },
    { label: `All scored places (${countStates(allLatest)} in ${latestYear})`, match: () => true },
  ];
  const flaggedStudyStates = ['PA', 'NV']
    .filter((abbr) => ericLatest.includes(abbr))
    .map((abbr) => stateName(store, abbr));
  const yearRange = displayYears.length === 1 ? `${firstYear}` : `${firstYear} to ${latestYear}`;

  return {
    id: 'ritter-tolbert-cea',
    eyebrow: `Ritter and Tolbert (2024), ${yearRange} · Outside research index`,
    heading: 'How did an outside research index score these years?',
    text:
      `As background for ${yearRange}, researchers Michael Ritter and Caroline Tolbert built a 0-to-100 County Election Administration Index from 19 measures. ` +
      'This is the researchers’ own index, not a Civic Tech DC grade. Higher numbers reflect what those researchers scored as stronger administration.',
    table: {
      columns: ['Group', `Places scored in ${latestYear}`, ...displayYears.map((yr) => `${yr} median (0–100)`)],
      rows: groups.map((g) => [{ text: g.label, ...(g.to ? { to: g.to } : {}) }, countCell(g.match), ...displayYears.map((yr) => medianCell(yr, g.match))]),
    },
    note: [
      'Ritter and Tolbert include ERIC membership as one of the 19 measures inside this index, so higher medians in ERIC-member states cannot be read as proof that ERIC improved administration.',
      displayYears.length > 1
        ? `Each year’s ERIC median covers only the places flagged in ERIC that year (${countStates(ericFirst)} in ${firstYear} and ${countStates(ericLatest)} in ${latestYear}), not a fixed group of states.`
        : `The ERIC median covers the places flagged in ERIC in ${latestYear} (${countStates(ericLatest)}).`,
      flaggedStudyStates.length > 0
        ? `${joinWords(flaggedStudyStates)} ${flaggedStudyStates.length === 1 ? 'is' : 'are'} included inside the ERIC row.`
        : '',
      'Medians weight each county or office row equally, not by voters, and include city election boards in Illinois and Missouri plus Maine’s two overseas and military rows.',
      'Scores depend on what offices reported, treat Alaska as one statewide row, and use Connecticut’s eight older counties (replaced by planning regions in 2022). In this file, the researchers’ ERIC flag is blank (not 0) for states outside ERIC.',
    ].filter(Boolean).join(' '),
    link: { label: 'Open the Ritter and Tolbert index table', to: `/data/${CEA_TABLE}` },
    source: { label: 'Ritter and Tolbert (Harvard Dataverse)', href: CEA_DOI_URL },
  };
}

/**
 * Loads Story 12 panels for `/topics/voter-rolls`. Gracefully omits either panel
 * when its optional Parquet table is absent or contains no usable rows.
 */
export async function ericRctOutreachPanels(
  store: CoreStore,
  loadOptional: OptionalTableLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const loadTable = (alias: string, columns: readonly string[]): Promise<Row[]> =>
    loadOptional === loadOptionalParquetTable && !store.catalog?.tableMap?.has(alias)
      ? Promise.resolve([])
      : loadOptional(alias, [...columns]);
  const [rctRows, ceaRows] = await Promise.all([loadTable(RCT_TABLE, RCT_COLUMNS), loadTable(CEA_TABLE, CEA_COLUMNS)]);
  return [buildRctPanel(store, rctRows), buildRitterTolbertPanel(store, ceaRows)].filter((p): p is DataPanel => p !== null);
}
