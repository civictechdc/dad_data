/**
 * Metadata index of primary-source corrections from both:
 *   - `site/src/data/table_corrections.csv` (`site_overlay`: applied when tables load on this site;
 *     raw Parquet/CSV downloads pre-date these fixes)
 *   - `answers/assets/table_corrections.csv` (`build_applied`: applied in-memory by `answers.py` when
 *     building derived answer tables; raw input source Parquets remain as published, while the derived
 *     answer tables bake the fixes in)
 *
 * Uses `./sources.js` so both the Express server and the static browser build read the exact same files.
 */
import { loadBuildTableCorrections, loadSiteTableCorrections } from './sources.js';

export type TableCorrectionScope = 'site_overlay' | 'build_applied' | 'applied_downstream';

export interface TableCorrectionEntry {
  key: string;
  column: string;
  was: string;
  value: string;
  source: string;
  reason: string;
  scope: TableCorrectionScope;
  /** Published derived table where a raw-source `applied_downstream` fix is baked in. */
  appliedInAlias?: string;
  /** Original input table name in `answers/assets/table_corrections.csv` when aggregated into a derived table. */
  sourceTable?: string;
}

export interface TableCorrectionsInfo {
  count: number;
  scope: TableCorrectionScope;
  scopes: TableCorrectionScope[];
  /** Distinct published derived table aliases where `applied_downstream` fixes take effect. */
  appliedInAliases?: string[];
  entries: TableCorrectionEntry[];
}

export interface TableCorrectionSummary {
  alias: string;
  name: string;
  count: number;
  scope: TableCorrectionScope;
  scopes: TableCorrectionScope[];
}

export interface BuildTableTarget {
  /** Published derived table whose Parquet download actually bakes these build-time fixes in. */
  bakedIntoAlias: string;
  /** Published raw source table left unmodified on disk so visitors can be warned and linked to `bakedIntoAlias`. */
  rawSourceAlias?: string;
}

/**
 * Explicit mapping from internal `answers/assets/table_corrections.csv` table names to published catalog aliases:
 *   - `bakedIntoAlias`: the derived published table where `answers.py` writes the corrected values.
 *   - `rawSourceAlias`: the raw published `source` table (still as-published on disk) that visitors may download.
 */
export const BUILD_TABLE_TARGETS: Readonly<Record<string, BuildTableTarget>> = {
  law_in_force_elections: {
    bakedIntoAlias: 'law-in-force-master-panel',
    rawSourceAlias: 'law-in-force-elections',
  },
  audit_recount_laws: {
    bakedIntoAlias: 'law-in-force-master-panel',
    rawSourceAlias: 'verified-voting-audit-recount-laws',
  },
  covi_raw_statutory: {
    bakedIntoAlias: 'law-in-force-master-panel',
    rawSourceAlias: 'covi-raw-statutory-1996-2024',
  },
  voter_removal_scores: {
    bakedIntoAlias: 'sentinel-churn-anomaly-scores',
  },
};

const SCOPE_ORDER: readonly TableCorrectionScope[] = ['site_overlay', 'build_applied', 'applied_downstream'];

function summarizeScopes(entries: readonly TableCorrectionEntry[]): {
  scope: TableCorrectionScope;
  scopes: TableCorrectionScope[];
} {
  const present = new Set(entries.map((e) => e.scope));
  const scopes = SCOPE_ORDER.filter((s) => present.has(s));
  const primary: TableCorrectionScope = scopes.includes('site_overlay')
    ? 'site_overlay'
    : scopes.includes('build_applied')
      ? 'build_applied'
      : 'applied_downstream';
  return { scope: primary, scopes };
}

export interface TableCorrectionsIndex {
  /** Entries indexed by every catalog alias (including raw source `applied_downstream` notices). */
  byAlias: Map<string, readonly TableCorrectionEntry[]>;
  /** Canonical deduplicated entries per effective table (`site_overlay` + `build_applied`) for summary totals. */
  canonicalByAlias: Map<string, readonly TableCorrectionEntry[]>;
}

/** Pure builder over raw CSV rows (DI seam for unit tests without touching module caches or filesystem). */
export function buildTableCorrectionsIndex(
  siteRows: ReadonlyArray<Record<string, string>>,
  buildRows: ReadonlyArray<Record<string, string>>,
): TableCorrectionsIndex {
  const byAlias = new Map<string, TableCorrectionEntry[]>();
  const canonicalByAlias = new Map<string, TableCorrectionEntry[]>();
  const push = (map: Map<string, TableCorrectionEntry[]>, alias: string, entry: TableCorrectionEntry) => {
    const existing = map.get(alias);
    if (existing) existing.push(entry);
    else map.set(alias, [entry]);
  };

  for (const row of siteRows) {
    const alias = (row.table ?? '').trim();
    if (!alias) continue;
    const entry: TableCorrectionEntry = {
      key: row.key ?? '',
      column: row.column ?? '',
      was: row.was ?? '',
      value: row.value ?? '',
      source: row.source ?? '',
      reason: row.reason ?? '',
      scope: 'site_overlay',
    };
    push(byAlias, alias, entry);
    push(canonicalByAlias, alias, entry);
  }

  for (const row of buildRows) {
    const rawTable = (row.table ?? '').trim();
    if (!rawTable) continue;
    const target = BUILD_TABLE_TARGETS[rawTable] ?? { bakedIntoAlias: rawTable.replace(/_/g, '-') };
    const bakedEntry: TableCorrectionEntry = {
      key: row.key ?? '',
      column: row.column ?? '',
      was: row.was ?? '',
      value: row.value ?? '',
      source: row.source ?? '',
      reason: row.reason ?? '',
      scope: 'build_applied',
      sourceTable: rawTable,
    };
    push(byAlias, target.bakedIntoAlias, bakedEntry);
    push(canonicalByAlias, target.bakedIntoAlias, bakedEntry);

    if (target.rawSourceAlias && target.rawSourceAlias !== target.bakedIntoAlias) {
      push(byAlias, target.rawSourceAlias, {
        key: row.key ?? '',
        column: row.column ?? '',
        was: row.was ?? '',
        value: row.value ?? '',
        source: row.source ?? '',
        reason: row.reason ?? '',
        scope: 'applied_downstream',
        appliedInAlias: target.bakedIntoAlias,
        sourceTable: rawTable,
      });
    }
  }

  return { byAlias, canonicalByAlias };
}

let cachedIndex: TableCorrectionsIndex | null = null;

function defaultIndex(): TableCorrectionsIndex {
  cachedIndex ??= buildTableCorrectionsIndex(loadSiteTableCorrections(), loadBuildTableCorrections());
  return cachedIndex;
}

/** Primary-source corrections for one catalog table alias, or null when none exist. Returns a fresh copy. */
export function tableCorrectionsForAlias(
  alias: string,
  index: TableCorrectionsIndex = defaultIndex(),
): TableCorrectionsInfo | null {
  const entries = index.byAlias.get(alias);
  if (!entries || entries.length === 0) return null;
  const copied = entries.map((e) => ({ ...e }));
  const { scope, scopes } = summarizeScopes(copied);
  const appliedInAliases = [...new Set(copied.flatMap((e) => (e.appliedInAlias ? [e.appliedInAlias] : [])))];
  return {
    count: copied.length,
    scope,
    scopes,
    ...(appliedInAliases.length > 0 ? { appliedInAliases } : {}),
    entries: copied,
  };
}

/** Canonical per-table correction counts across site overlays and build-applied derived tables (zero double-counting). */
export function allTableCorrectionSummaries(
  datasets: ReadonlyArray<{ alias: string; name: string }>,
  index: TableCorrectionsIndex = defaultIndex(),
): TableCorrectionSummary[] {
  const nameByAlias = new Map(datasets.map((d) => [d.alias, d.name]));
  const summaries: TableCorrectionSummary[] = [];
  for (const [alias, entries] of index.canonicalByAlias) {
    const { scope, scopes } = summarizeScopes(entries);
    summaries.push({
      alias,
      name: nameByAlias.get(alias) ?? alias,
      count: entries.length,
      scope,
      scopes,
    });
  }
  return summaries.sort((a, b) => b.count - a.count || a.alias.localeCompare(b.alias));
}
