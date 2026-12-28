/**
 * Metadata index of primary-source corrections from both:
 *   - `site/src/data/table_corrections.csv` (`site_overlay`: applied when tables load on this site)
 *   - `answers/assets/table_corrections.csv` (`build_applied`: baked into published answer tables during build)
 *
 * Uses `./sources.js` so both the Express server and the static browser build read the exact same files.
 */
import { loadBuildTableCorrections, loadSiteTableCorrections } from './sources.js';

export type TableCorrectionScope = 'site_overlay' | 'build_applied';

export interface TableCorrectionEntry {
  key: string;
  column: string;
  was: string;
  value: string;
  source: string;
  reason: string;
  scope: TableCorrectionScope;
}

export interface TableCorrectionsInfo {
  count: number;
  scope: TableCorrectionScope;
  scopes: TableCorrectionScope[];
  entries: TableCorrectionEntry[];
}

export interface TableCorrectionSummary {
  alias: string;
  name: string;
  count: number;
  scope: TableCorrectionScope;
  scopes: TableCorrectionScope[];
}

/** Explicit map from internal `answers/assets/table_corrections.csv` table names to live catalog aliases. */
export const BUILD_TABLE_TO_CATALOG_ALIAS: Readonly<Record<string, string>> = {
  law_in_force_elections: 'law-in-force-elections',
  audit_recount_laws: 'verified-voting-audit-recount-laws',
  covi_raw_statutory: 'covi-raw-statutory-1996-2024',
  voter_removal_scores: 'sentinel-churn-anomaly-scores',
};

const SCOPE_ORDER: readonly TableCorrectionScope[] = ['site_overlay', 'build_applied'];

function resolveCatalogAlias(tableName: string, scope: TableCorrectionScope): string {
  if (scope === 'build_applied') {
    return BUILD_TABLE_TO_CATALOG_ALIAS[tableName] ?? tableName.replace(/_/g, '-');
  }
  return tableName;
}

function summarizeScopes(entries: readonly TableCorrectionEntry[]): {
  scope: TableCorrectionScope;
  scopes: TableCorrectionScope[];
} {
  const present = new Set(entries.map((e) => e.scope));
  const scopes = SCOPE_ORDER.filter((s) => present.has(s));
  return {
    scope: scopes.includes('site_overlay') ? 'site_overlay' : 'build_applied',
    scopes,
  };
}

let cachedByAlias: Map<string, TableCorrectionEntry[]> | null = null;

function indexCorrections(): Map<string, TableCorrectionEntry[]> {
  if (cachedByAlias) return cachedByAlias;
  const byAlias = new Map<string, TableCorrectionEntry[]>();
  const addRows = (rows: Array<Record<string, string>>, scope: TableCorrectionScope) => {
    for (const row of rows) {
      const rawTable = (row.table ?? '').trim();
      if (!rawTable) continue;
      const alias = resolveCatalogAlias(rawTable, scope);
      const entry: TableCorrectionEntry = {
        key: row.key ?? '',
        column: row.column ?? '',
        was: row.was ?? '',
        value: row.value ?? '',
        source: row.source ?? '',
        reason: row.reason ?? '',
        scope,
      };
      const existing = byAlias.get(alias);
      if (existing) existing.push(entry);
      else byAlias.set(alias, [entry]);
    }
  };
  addRows(loadSiteTableCorrections(), 'site_overlay');
  addRows(loadBuildTableCorrections(), 'build_applied');
  cachedByAlias = byAlias;
  return byAlias;
}

/** Primary-source corrections for one catalog table alias, or null when none exist. */
export function tableCorrectionsForAlias(alias: string): TableCorrectionsInfo | null {
  const entries = indexCorrections().get(alias);
  if (!entries || entries.length === 0) return null;
  const { scope, scopes } = summarizeScopes(entries);
  return {
    count: entries.length,
    scope,
    scopes,
    entries,
  };
}

/** Per-table correction counts across both site overlays and build-applied answer corrections. */
export function allTableCorrectionSummaries(
  datasets: ReadonlyArray<{ alias: string; name: string }>,
): TableCorrectionSummary[] {
  const nameByAlias = new Map(datasets.map((d) => [d.alias, d.name]));
  const summaries: TableCorrectionSummary[] = [];
  for (const [alias, entries] of indexCorrections()) {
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
