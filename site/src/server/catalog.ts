// What the catalog says about each table. No network or file access, so any part of the site can use it.

/** Each layer is built from the one before it. The catalog says which one a table is in. */
export const CATALOG_LAYERS = ['source', 'linked', 'answers'] as const;
export type CatalogLayer = (typeof CATALOG_LAYERS)[number] | 'unlabeled';

export const DDK_VIEWER_ORIGIN = 'https://ddk.spicygov.ai';
export const DDK_CATALOG_ID = 'eavs-clc';

/** Search snippets and catalog labels sometimes contain internal record identifiers. */
export function publicText(value: string | null | undefined): string {
  return (value ?? '').replace(/\b(?:urn:[^\s]+|sha256:[^\s]+|[0-9a-f]{32,})\b/gi, '').trim();
}

export function tableLabel(alias: string): string {
  const words = publicText(alias).replace(/[-_]/g, ' ');
  return words ? words[0]!.toUpperCase() + words.slice(1) : 'Data table';
}

/** Direct web-viewer link for a published table in the DDK catalog. */
export function ddkDatasetUrl(alias: string): string {
  return `${DDK_VIEWER_ORIGIN}/dataset?catalog=${encodeURIComponent(DDK_CATALOG_ID)}&dataset=${encodeURIComponent(alias)}`;
}

/** Reads the catalog's own `layer`, or the `layer:...` tag that older releases have. Never guesses from the table's name. */
export function datasetLayer(dataset: { layer?: unknown; tags?: unknown } | undefined): CatalogLayer {
  const tags = Array.isArray(dataset?.tags) ? dataset.tags.map(String) : [];
  const layer = dataset?.layer ?? tags.find((t) => t.startsWith('layer:'))?.slice('layer:'.length);
  return CATALOG_LAYERS.find((l) => l === layer) ?? 'unlabeled';
}

/** Who released the original data, and the terms they set. */
export interface CatalogPublisher {
  name: string;
  url?: string;
  license?: { name: string; url?: string };
}

/** Columns and cardinality read from the open table toward the other table. */
export interface CatalogJoin {
  direction: 'outgoing' | 'incoming';
  alias: string;
  columns: string[];
  otherColumns: string[];
  cardinality: string;
  meaning: string;
  condition?: string;
  otherCondition?: string;
  externalCatalog?: string;
}

export interface CatalogDatasetMeta {
  alias: string;
  name: string;
  layer: CatalogLayer;
  description: string;
  rows: number;
  sizeBytes: number;
  columns: string[];
  columnDetails: Array<{ name: string; type: string; description: string }>;
  /** What one row stands for. */
  rowMeaning: string;
  /** What a reader should know before using the table, one plain sentence or two each. */
  warnings: string[];
  /** Details for people who work with the file. Older releases have only these, under `limitations`. */
  technicalNotes: string;
  publishers: CatalogPublisher[];
  /** The tables in this catalog that it was made from. */
  madeFrom: string[];
  /** Resolve only for table details. JSON serialization skips this lookup in the static engine catalog. */
  joins?: () => readonly CatalogJoin[];
  /** The places and years that it covers. */
  geography: string;
  years: string;
  /** How to cite the table. Older releases have none worth copying. */
  citation: string;
  /** Who made the table: a publisher, a third party, a rule or a model. */
  origin: string;
  /** The catalog's subject tags. */
  subjects: string[];
  /** Most tables are one file. A few are split by state. */
  files: Array<{ name: string; url: string; rows: number; sizeBytes: number }>;
  /** Preserved in stripped static-build catalogs so browser-computed summaries keep exact shard counts. */
  fileCount?: number;
  /** SHA-256 hex digest of the primary Parquet file, preserved for press-kit receipts. */
  sha256?: string | null;
  url: string | null;
}

export interface DdkCatalogState {
  fetchedAt: number;
  catalogVersion: string;
  activeReleaseId: string;
  releaseManifestUrl: string;
  datasets: CatalogDatasetMeta[];
  tableMap: Map<string, { url: string; rows: number; sizeBytes: number; sha256: string | null; memberCount?: number }>;
}

type Json = Record<string, any>;

const text = (value: unknown) => typeof value === 'string' ? value.trim() : '';

/** A path is a sequence of field steps. Never shorten a malformed compound key. */
function pathName(path: unknown): string {
  if (typeof path === 'string') return path.trim();
  if (!Array.isArray(path) || !path.length) return '';
  const parts = path.map((step) => step?.each === true ? '[]' : text(step?.field));
  return parts.every(Boolean) ? parts.join('.').replaceAll('.[]', '[]') : '';
}

function joinEndpoint(raw: Json | undefined, catalogId: string) {
  if (!raw || typeof raw !== 'object') return null;
  const peer = text(raw.external ?? raw.catalog ?? raw.externalCatalog);
  if (!peer && ('external' in raw || 'catalog' in raw || 'externalCatalog' in raw)) return null;
  const externalCatalog = peer && peer !== catalogId && peer !== DDK_CATALOG_ID ? peer : undefined;
  const alias = text(raw.dataset) || text(raw.externalDataset);
  const paths: unknown = raw.paths ?? raw.externalKeyFields;
  // An external reference may name only its catalog. Preserve the source key without guessing the target.
  if (raw.external && externalCatalog && paths === undefined) {
    return { alias, columns: [], externalCatalog, condition: undefined };
  }
  if ((!alias && !externalCatalog) || !Array.isArray(paths) || !paths.length) return null;
  const columns = paths.map(pathName);
  if (columns.some((column) => !column)) return null;
  const clauses: string[] = [];
  if (raw.when !== undefined) {
    const conditions = raw.when?.all ?? [raw.when];
    if (!Array.isArray(conditions) || conditions.length === 0) return null;
    for (const rule of conditions) {
      const field = text(rule?.field);
      if (!field || !['boolean', 'number', 'string'].includes(typeof rule.equals)) return null;
      clauses.push(`${field} = ${JSON.stringify(rule.equals)}`);
    }
  }
  return { alias, columns, externalCatalog, condition: clauses.join(' and ') || undefined };
}

/** Index each published equality once. A peer catalog can reuse a local alias. */
function joinsByTable(catalog: Json) {
  const index = new Map<string, CatalogJoin[]>();
  if (!Array.isArray(catalog.relationships)) return index;
  for (const link of catalog.relationships) {
    if (!link || (link.match !== undefined && link.match !== 'equal')) continue;
    const source = joinEndpoint(link.source, text(catalog.id));
    const target = joinEndpoint(link.target, text(catalog.id));
    if (!source || !target || !source.columns.length) continue;
    if (target.columns.length && source.columns.length !== target.columns.length) continue;
    const cardinality = text(link.cardinality);
    const reverse = cardinality === 'many_to_one' ? 'one_to_many' : cardinality === 'one_to_many' ? 'many_to_one' : cardinality;
    for (const direction of ['outgoing', 'incoming'] as const) {
      const [here, other] = direction === 'outgoing' ? [source, target] : [target, source];
      if (here.externalCatalog) continue;
      const joins = index.get(here.alias) ?? [];
      joins.push({
        direction, alias: other.alias, columns: here.columns, otherColumns: other.columns,
        cardinality: direction === 'outgoing' ? cardinality : reverse,
        meaning: text(link.meaning),
        condition: here.condition, otherCondition: other.condition, externalCatalog: other.externalCatalog,
      });
      index.set(here.alias, joins);
    }
  }
  return index;
}

/** D36 puts licenses and overflow credits in source notes. Decode our own display format only. */
function sourceCredits(record: Json): CatalogPublisher[] {
  const credits = new Map<string, CatalogPublisher>();
  for (const publisher of record.publishers ?? []) credits.set(publisher.name, publisher);
  for (const note of record.cautions ?? []) {
    if (!note.summary?.startsWith('Source terms for publishers ')) continue;
    for (const line of String(note.details ?? '').split('\n')) {
      const match = /^(.+) — (.+?)(?: (https?:\/\/\S+))?$/.exec(line);
      if (!match) continue;
      const [, name, label, url] = match;
      if (!name || !label || credits.get(name)?.license) continue;
      const source = credits.get(name) ?? { name, url: note.evidence?.find((e: Json) => e.label === name)?.url };
      credits.set(name, { ...source, license: { name: label, ...(url ? { url } : {}) } });
    }
  }
  return [...credits.values()];
}

/** What the catalog says about where each table came from, by the table's id. */
export function catalogRecords(catalog: Json): (id: string, alias: string, limitations: string) => Pick<
  CatalogDatasetMeta,
  'warnings' | 'technicalNotes' | 'publishers' | 'madeFrom' | 'joins' | 'geography' | 'years' | 'citation'
> {
  const extensions: Json = catalog?.extensions?.['urn:ddk:catalog:assembly']?.projectExtensions?.[0]?.extensions ?? {};
  const discovery: Json = extensions['urn:ddk:publisher:discovery'] ?? {};
  const records = new Map<string, Json>((discovery.records ?? []).map((r: Json) => [String(r.target?.datasetId), r]));
  // Older releases name the catalog's own makers where they don't know who published the original.
  const makers = new Set((discovery.guides ?? []).map((g: Json) => g.author?.url).filter(Boolean));
  const links: Json[] = extensions['urn:ddk:lineage:derivations'] ?? [];
  const joins = joinsByTable(catalog);

  return (id, alias, limitations) => {
    const record = records.get(id) ?? {};
    const related = joins.get(alias);
    const reviewed = Array.isArray(discovery.defaults?.terms);
    const isPlain = reviewed || typeof record.technicalNotes === 'string';
    const notes = reviewed
      ? (record.cautions ?? []).filter((c: Json) => c.summary?.startsWith('Publisher technical notes, part '))
          .map((c: Json) => c.details).join('')
      : record.technicalNotes;
    const publishers = reviewed ? sourceCredits(record) : record.publishers ?? [];
    const warnings = isPlain ? limitations.split('\n').filter(Boolean) : [];
    if (reviewed) {
      for (const term of record.terms ?? discovery.defaults.terms) {
        if (term.scope === 'data' && term.label && !warnings.includes(term.label)) warnings.push(term.label);
      }
    }
    const [start, end] = [record.coverage?.period?.start, record.coverage?.period?.end].map((d) => String(d ?? '').slice(0, 4));
    return {
      warnings,
      technicalNotes: isPlain ? notes : limitations,
      publishers: publishers.filter((p: Json) => p.name && !makers.has(p.url)),
      madeFrom: links.filter((l) => l.downstream === alias).map((l) => String(l.upstream)),
      ...(related ? { joins: () => related } : {}),
      geography: String(record.coverage?.geography ?? ''),
      years: start && end && start !== end ? `${start} to ${end}` : start || end || '',
      citation: isPlain ? String(record.citation?.text ?? '') : '',
    };
  };
}

/** Which rows of a table to read. The columns must include the ones named here. */
export interface RowChoice {
  /** Only this year's rows. */
  year?: number;
  /** Only the rows about these survey questions. */
  questions?: readonly string[];
  /** Only the rows that `keeps` lets through, which looks at the columns in `needs`. The name tells this read from others. */
  only?: { name: string; needs: readonly string[]; keeps: (row: Record<string, unknown>) => boolean };
}

/** Names one read of a table: the table, the columns and, if only some were asked for, the rows. */
export function tableKey(tableName: string, columns?: string[], { year, questions, only }: RowChoice = {}): string {
  const key = columns && columns.length > 0 ? `${tableName}::${columns.join(',')}` : tableName;
  return [key, ...(year === undefined ? [] : [year]), ...(questions ? [questions.join(',')] : []), ...(only ? [only.name] : [])].join('::');
}
