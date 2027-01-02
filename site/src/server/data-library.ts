/** The data library: every table in the live catalog, grouped by layer, topic and theme. */
import { CATALOG_LAYERS, ddkDatasetUrl, type CatalogDatasetMeta, type DdkCatalogState } from './catalog.js';
import { loadOptionalParquetTable } from './sources.js';
import { tableCorrectionsForAlias } from './table-corrections-meta.js';
import { COMPANION_COVERAGE_SPECS, DATA_LIBRARY_THEMES, LAYER_LABELS, PLACE_TABLES, TOPIC_BY_SLUG, TOPICS, topicsOfTable, type CompanionCoverage } from './topics.js';
import type { DataLibraryResponse, DataLibraryTheme, TableDetailResponse, TableSummary } from './types.js';

/** Ready-made tables first, the way a reader would want them. */
const LAYER_ORDER = [...CATALOG_LAYERS].reverse();

const ORIGIN_LABELS: Record<string, string> = {
  publisher: 'Released by the publisher',
  third_party: 'Released by someone other than the original publisher',
  rule: 'Worked out from other tables by fixed rules',
  model: 'Estimated by a statistical model',
};

/** Extra plain-English disclosures attached to specific tables across both library cards and detail pages. */
const TABLE_EXTRA_WARNINGS: Record<string, { match: RegExp; text: string }> = {
  'polling-wait-times-mrp-county': {
    match: /not (?:statistical-)?model(?:ed)? estimates?|keeps [“"]mrp[”"]/i,
    text: 'These are direct weighted survey averages for people who voted in person, from about 200 voters per state (using 0, 5, 20, 45, or 75 minutes for the survey’s five time brackets), not statistical-model estimates. The table keeps “mrp” in its code name only so existing links keep working.',
  },
  'nv-ballots-by-county': {
    match: /Confidential/,
    text: 'Clark County’s official public 2026 ballot-record file uses the word “Confidential” in its file name. It is a public release from the county website, not a leaked file. Where few people voted, the county masks counts with a star (*) to protect ballot secrecy.',
  },
  'me-absentee-panel-cohorts': {
    match: /never add.*official.*absentee|do_not_union_with_me_absentee_summary/i,
    text: 'Never add these to Maine’s official county absentee totals, because both count the same ballots. Groups under 11, and groups that would reveal them by subtraction, are hidden and never shown as zero.',
  },
  'ut-nvra-panel-cohorts': {
    match: /never add.*official.*removal|do_not_union_with_ut_nvra_monthly/i,
    text: 'Never add these to Utah’s official monthly voter-removal totals, because both count the same voters. Groups under 11, and groups that would reveal them by subtraction, are hidden and never shown as zero.',
  },
  'nv-washoe-mail-cure-transit': {
    match: /under 11.*hidden|k_suppressed/i,
    text: 'Covers Washoe County, Nevada only. Groups under 11, and groups that would reveal them by subtraction, are hidden and never shown as zero. The days include the time a ballot spent at the voter’s home.',
  },
  'federated-cisa-dotgov-coverage': {
    match: /cybersecurity score|does not (?:measure|evaluate) (?:website |office )?(?:cyber)?security/i,
    text: 'Measures verified CISA .gov domain registration only — never a cybersecurity score or a check of whether an election office is official. Many local offices share a county domain or use .us, .org, or state portals.',
  },
  'state-election-legislation': {
    match: /proposed.*enacted|introduced bill is not (?:enacted )?law/i,
    text: 'An introduced bill is not enacted law. We search LegiScan (CC BY 4.0) for election words, which also finds bills that only mention an election. LegiScan puts all bills of a two-year session in its first year. The staff of the National Conference of State Legislatures (NCSL) choose the bills on their own list. So the two can be far apart.',
  },
  'federal-voting-judges-summary': {
    match: /alongside.*(?:never|not).*explanation|court context only/i,
    text: 'Shows how many judges there are, and which party’s president appointed them, alongside federal voting-rights lawsuits. The judges are context only. The numbers don’t say why a lawsuit was filed or how a court ruled.',
  },
};

function tableWarnings(d: CatalogDatasetMeta): string[] {
  const extra = TABLE_EXTRA_WARNINGS[d.alias];
  return extra && !d.warnings.some((w) => extra.match.test(w)) ? [...d.warnings, extra.text] : d.warnings;
}

function tableOriginLabel(d: CatalogDatasetMeta): string {
  return d.alias === 'polling-wait-times-mrp-county' && d.origin === 'model'
    ? 'Direct weighted averages from a voter survey'
    : (ORIGIN_LABELS[d.origin] ?? '');
}

function topicName(slug: string): string {
  return slug === PLACE_TABLES.slug ? PLACE_TABLES.name : TOPIC_BY_SLUG[slug]!.name;
}

function summarize(d: CatalogDatasetMeta): TableSummary {
  const fileCount = d.files.length > 0 ? d.files.length : (d.fileCount ?? 0);
  const singleFileUrl = fileCount === 1 ? (d.files[0]?.url ?? d.url ?? null) : null;
  return {
    alias: d.alias,
    name: d.name,
    layer: d.layer,
    layerName: LAYER_LABELS[d.layer].name,
    description: d.description,
    topics: topicsOfTable(d.alias, d.subjects).map((slug) => ({ slug, name: topicName(slug) })),
    rows: d.rows,
    sizeBytes: d.sizeBytes,
    columnCount: d.columns.length,
    publishers: d.publishers.map((p) => p.name),
    rowMeaning: d.rowMeaning,
    geography: d.geography,
    years: d.years,
    origin: tableOriginLabel(d),
    warnings: tableWarnings(d),
    fileCount,
    parquetUrl: singleFileUrl,
    ddkViewerUrl: ddkDatasetUrl(d.alias),
  };
}

function byLayer(a: TableSummary, b: TableSummary): number {
  const rank = (t: TableSummary) => {
    const i = LAYER_ORDER.findIndex((l) => l === t.layer);
    return i < 0 ? LAYER_ORDER.length : i;
  };
  return rank(a) - rank(b) || a.name.localeCompare(b.name);
}

/** Splits a long note into its sentences, so a page can list them. "U.S. Census" and "Smith v. Jones" stay whole. */
export function sentences(text: string): string[] {
  return text
    .split(/(?<!\b(?:[A-Z]|vs|v|al|e\.g|i\.e|No|St|Inc|approx))\.\s+(?=[A-Z0-9(])/)
    .map((s) => s.trim().replace(/\.?$/, '.'))
    .filter((s) => s !== '.');
}

/** A layer's most-described tables by size, so the examples follow the catalog. */
function examplesFor(tables: TableSummary[]): string[] {
  const seen = new Set<string>();
  const names: string[] = [];
  for (const t of [...tables].sort((a, b) => b.rows - a.rows)) {
    const topic = t.topics[0]!.name;
    if (seen.has(topic)) continue;
    seen.add(topic);
    names.push(topic.toLowerCase());
    if (names.length === 3) break;
  }
  return names;
}

export function buildDataLibrary(catalog: DdkCatalogState): DataLibraryResponse {
  const tables = catalog.datasets.map(summarize).sort(byLayer);
  const present = new Set(tables.map((t) => t.alias));
  const layers = [...LAYER_ORDER, 'unlabeled' as const].flatMap((layer) => {
    const own = tables.filter((t) => t.layer === layer);
    return own.length > 0 ? [{ layer, ...LAYER_LABELS[layer], count: own.length, examples: examplesFor(own) }] : [];
  });
  const topics = [...TOPICS.map((t) => t.slug), PLACE_TABLES.slug]
    .map((slug) => ({
      slug,
      name: topicName(slug),
      count: tables.filter((t) => t.topics.some((x) => x.slug === slug)).length,
    }))
    .filter((t) => t.count > 0);
  const themes: DataLibraryTheme[] = DATA_LIBRARY_THEMES.map((theme) => {
    const aliases = theme.aliases.filter((a) => present.has(a));
    return {
      slug: theme.slug,
      name: theme.name,
      description: theme.description,
      count: aliases.length,
      aliases,
    };
  }).filter((t) => t.count > 0);
  return { releaseId: catalog.activeReleaseId, layers, topics, themes, tables };
}

export function tablesForTopic(catalog: DdkCatalogState, slug: string): TableSummary[] {
  return catalog.datasets
    .map(summarize)
    .filter((t) => t.topics.some((x) => x.slug === slug))
    .sort(byLayer);
}

/** Index only published place keys, once per release. A city or statewide row has no county match. */
export async function loadCompanionCoverage(
  catalog: DdkCatalogState,
  read: (alias: string, columns: string[]) => Promise<Record<string, unknown>[]> = loadOptionalParquetTable,
): Promise<CompanionCoverage> {
  const specs = COMPANION_COVERAGE_SPECS.filter((spec) => catalog.tableMap.has(spec.alias));
  const entries = await Promise.all(specs.map(async (spec) => {
    const rows = await read(spec.alias, [...spec.columns]);
    const places = new Set<string>();
    for (const row of rows) {
      const state = String(row[spec.stateColumn] ?? row.State_Abbr ?? row.state_abbr ?? '').trim().toUpperCase();
      if (!/^[A-Z]{2}$/.test(state)) continue;
      places.add(state);
      if (spec.countyColumn) {
        const fips = String(row[spec.countyColumn] ?? '').trim();
        if (/^\d{5}$/.test(fips)) places.add(`${state}:${fips}`);
      }
    }
    return [spec.alias, places] as const;
  }));
  return new Map(entries);
}

/** Looks up live catalog summaries in curated order, silently omitting aliases absent from the catalog. */
export function companionTablesFor(catalog: DdkCatalogState, aliases: readonly string[]): TableSummary[] {
  const byAlias = new Map(catalog.datasets.map((d) => [d.alias, d]));
  const seen = new Set<string>();
  const out: TableSummary[] = [];
  for (const alias of aliases) {
    if (seen.has(alias)) continue;
    const dataset = byAlias.get(alias);
    if (!dataset) continue;
    seen.add(alias);
    out.push(summarize(dataset));
  }
  return out;
}

export function buildTableDetail(catalog: DdkCatalogState, alias: string): TableDetailResponse | null {
  const d = catalog.datasets.find((x) => x.alias === alias);
  if (!d) return null;
  const summary = summarize(d);
  const names = new Map(catalog.datasets.map((table) => [table.alias, table.name]));
  return {
    ...summary,
    releaseId: catalog.activeReleaseId,
    technicalNotes: sentences(d.technicalNotes),
    sources: d.publishers,
    madeFrom: d.madeFrom.flatMap((from) => {
      const name = names.get(from);
      return name === undefined ? [] : [{ alias: from, name }];
    }),
    joins: (d.joins?.() ?? []).map((join) => ({
      ...join,
      name: join.externalCatalog ? null : names.get(join.alias) ?? null,
    })),
    citation: d.citation,
    columns: d.columnDetails,
    hasLicenseColumn: d.columns.some((c) => /^(data|(\w+_)?source)_license$/.test(c)),
    files: d.files,
    tableCorrections: tableCorrectionsForAlias(d.alias),
  };
}
