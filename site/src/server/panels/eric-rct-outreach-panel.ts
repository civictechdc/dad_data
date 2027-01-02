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
const K_SUPPRESSION_THRESHOLD = 11;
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
  return { text: `${percent(d.p1, 1)} and ${percent(d.p0, 1)} (${fmtSignedPoints(d.diff)} points, ${range})`, sort: d.diff };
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

    const registered = cleanNonNegInt(r.registered_n);
    const turnout = cleanNonNegInt(r.turnout_n);
    const turnoutRegDenom = cleanNonNegInt(r.turnout_among_registered_denom_n);
    const demReg = cleanNonNegInt(r.dem_registered_n);
    const repReg = cleanNonNegInt(r.rep_registered_n);
    if ([eligible, registered, turnout, turnoutRegDenom, demReg, repReg].some((v) => v !== null && v >= 1 && v < K_SUPPRESSION_THRESHOLD)) {
      suppressedRows += 1;
      continue;
    }

    const arm: RctArm = {
      stateAbbr, stratum, arm: armRaw, eligible, registered, turnout, turnoutRegDenom, demReg, repReg,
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
  const stateNames = [...new Set(topLevel.map((p) => stateName(store, p.stateAbbr)))];
  const regResults = topLevel.flatMap((p) => (p.regDiff ? [{ name: stateName(store, p.stateAbbr), reg: p.regDiff }] : []));
  const registered = regResults.map(({ name, reg }, i) =>
    i === 0 ? `In ${name}, ${percent(reg.p1, 1)} of the people who got a card registered, and ${percent(reg.p0, 1)} of the others.` : `In ${name}, it was ${percent(reg.p1, 1)} and ${percent(reg.p0, 1)}.`,
  );
  const votes = topLevel.flatMap((p) => (p.turnoutDiff ? [{ name: stateName(store, p.stateAbbr), vote: p.turnoutDiff }] : []));
  const moreVoted = votes.length > 0 && votes.every(({ vote }) => vote.ciLow > 0)
    ? `${registered.length > 0 ? 'More of them voted, too' : 'More of the people who got a card voted'}: ${joinWords(votes.map(({ name, vote }) => `${percent(vote.p1, 1)} instead of ${percent(vote.p0, 1)} in ${name}`))}.`
    : '';
  // A range that includes zero means that chance alone could have made the difference.
  const noPartyGained = topLevel.every((p) => p.repShareDiff !== null && p.repShareDiff.ciLow <= 0 && p.repShareDiff.ciHigh >= 0);

  const hasLargerRegDenom = (arm: RctArm): arm is RctArm & { registered: number; turnoutRegDenom: number } =>
    arm.registered !== null && arm.turnoutRegDenom !== null && arm.turnoutRegDenom > arm.registered;
  const twoCounts = topLevel.flatMap(({ stateAbbr, treatment: t, control: c }) => {
    let smaller: string;
    let larger: string;
    if (hasLargerRegDenom(t) && hasLargerRegDenom(c)) {
      smaller = `${fmtInt(t.registered)} with a card and ${fmtInt(c.registered)} without`;
      larger = `${fmtInt(t.turnoutRegDenom)} and ${fmtInt(c.turnoutRegDenom)}`;
    } else if (hasLargerRegDenom(t)) {
      smaller = `${fmtInt(t.registered)} of the people who got a card`;
      larger = fmtInt(t.turnoutRegDenom);
    } else if (hasLargerRegDenom(c)) {
      smaller = `${fmtInt(c.registered)} of the people who got no card`;
      larger = fmtInt(c.turnoutRegDenom);
    } else {
      return [];
    }
    return [
      `The study has two counts of registered people in ${stateName(store, stateAbbr)}. This table shows the smaller one (${smaller}). The voters belong to the larger one (${larger}), so more people voted than registered here. Our data doesn't say how the two counts differ.`,
    ];
  });
  const hasPaSubstrata = paired.some((p) => p.key === 'PA:all_pa') && paired.some((p) => p.stateAbbr === 'PA' && !p.isTopLevel);

  const notes = [
    'Who got a card was decided at random, so the card is what set the two groups apart. The brackets show the difference in percentage points, and the range that it most likely falls in (95%). Where the range includes zero, chance alone could have made the difference. Whole households got a card or none, so the real ranges can be a little wider.',
    hasPaSubstrata ? 'The Philadelphia, Lehigh County, Berks County and rest-of-state rows are parts of Pennsylvania.' : '',
    ...twoCounts,
    'The study covers one election in these states. Others could see different results.',
    suppressedRows > 0 ? `${fmtInt(suppressedRows)} ${suppressedRows === 1 ? 'group is' : 'groups are'} hidden because fewer than 11 people were in it.` : '',
  ].filter(Boolean);

  return {
    id: 'eric-ebu-rct',
    eyebrow: 'Experiment by McDonald and others, 2016 election',
    heading: 'Do postcards get unregistered people to register?',
    text: [
      'States in ERIC, a group that compares voter lists, also write to people who can vote but aren\'t registered.',
      `Before the 2016 election, ${joinWords(stateNames)} sent postcards to ${fmtInt(totalTreated)} of them. ${fmtInt(totalStudied - totalTreated)} others, picked at random, got none.`,
      ...registered,
      moreVoted,
      noPartyGained ? 'Neither big party clearly gained: the share of Republicans among the new Republicans and Democrats was about the same with and without a card.' : '',
    ].filter(Boolean).join(' '),
    table: {
      columns: [
        'Place', 'Registered, with and without a card', 'Voted, with and without a card',
        'Republicans among new Republicans and Democrats', 'People studied, with and without a card',
      ],
      rows: paired.map((p) => {
        const to = stratumLink(store, p.stateAbbr, p.stratum);
        return [
          { text: p.label, ...(to ? { to } : {}) },
          fmtDiffCell(p.regDiff),
          fmtDiffCell(p.turnoutDiff),
          fmtDiffCell(p.repShareDiff),
          { text: `${fmtInt(p.treatment.eligible)} and ${fmtInt(p.control.eligible)}`, sort: p.totalEligible },
        ];
      }),
    },
    note: notes.join(' '),
    link: { label: 'Open the results of the experiment', to: `/data/${RCT_TABLE}` },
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
    { label: `Not in ERIC (${countStates(blankLatest)} in ${latestYear})`, match: (r) => r.ericFlag === 'blank' },
    { label: `All places (${countStates(allLatest)} in ${latestYear})`, match: () => true },
  ];
  const yearRange = displayYears.length === 1 ? `${firstYear}` : `${firstYear} to ${latestYear}`;

  return {
    id: 'ritter-tolbert-cea',
    eyebrow: `Ritter and Tolbert (2024), ${yearRange}`,
    heading: 'How do two researchers score the way elections are run?',
    text:
      `Michael Ritter and Caroline Tolbert gave ${fmtInt(latestRows.length)} counties and cities a score from 0 to 100 for ${latestYear}, made from 19 measures. ` +
      `A higher score means that elections are run better, in their view. It isn't our grade. The middle score of all places was ${medianCell(latestYear, () => true).text} in ${latestYear}` +
      (firstYear < latestYear ? `, and ${medianCell(firstYear, () => true).text} in ${firstYear}.` : '.'),
    table: {
      columns: ['Group', `Places scored in ${latestYear}`, ...displayYears.map((yr) => `Middle score, ${yr}`)],
      rows: groups.map((g) => [{ text: g.label, ...(g.to ? { to: g.to } : {}) }, countCell(g.match), ...displayYears.map((yr) => medianCell(yr, g.match))]),
    },
    note: [
      'Being in ERIC, the group of states that compares voter lists, is one of the 19 measures. So states in ERIC score higher for that alone, and the scores don\'t show that ERIC makes elections better.',
      displayYears.length > 1
        ? `The ERIC row has the states that were in ERIC each year: ${countStates(ericFirst)} in ${firstYear} and ${countStates(ericLatest)} in ${latestYear}.`
        : '',
      'Half of the places score above the middle score. Each place counts the same, whatever its number of voters. Scores depend on what election offices reported. Alaska is one row, and Connecticut has its eight old counties.',
    ].filter(Boolean).join(' '),
    link: { label: 'Open the table of scores', to: `/data/${CEA_TABLE}` },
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
