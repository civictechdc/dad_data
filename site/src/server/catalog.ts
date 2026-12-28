// What the catalog says about each table. No network or file access, so any part of the site can use it.

/** Each layer is built from the one before it. The catalog says which one a table is in. */
export const CATALOG_LAYERS = ['source', 'linked', 'answers'] as const;
export type CatalogLayer = (typeof CATALOG_LAYERS)[number] | 'unlabeled';

export const DDK_VIEWER_ORIGIN = 'https://ddk.spicygov.ai';
export const DDK_CATALOG_ID = 'eavs-clc';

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

/** What the catalog says about where each table came from, by the table's id. */
export function catalogRecords(catalog: Json): (id: string, alias: string, limitations: string) => Pick<
  CatalogDatasetMeta,
  'warnings' | 'technicalNotes' | 'publishers' | 'madeFrom' | 'geography' | 'years' | 'citation'
> {
  const extensions: Json = catalog?.extensions?.['urn:ddk:catalog:assembly']?.projectExtensions?.[0]?.extensions ?? {};
  const discovery: Json = extensions['urn:ddk:publisher:discovery'] ?? {};
  const records = new Map<string, Json>((discovery.records ?? []).map((r: Json) => [String(r.target?.datasetId), r]));
  // Older releases name the catalog's own makers where they don't know who published the original.
  const makers = new Set((discovery.guides ?? []).map((g: Json) => g.author?.url).filter(Boolean));
  const links: Json[] = extensions['urn:ddk:lineage:derivations'] ?? [];

  return (id, alias, limitations) => {
    const record = records.get(id) ?? {};
    const isPlain = typeof record.technicalNotes === 'string';
    const [start, end] = [record.coverage?.period?.start, record.coverage?.period?.end].map((d) => String(d ?? '').slice(0, 4));
    return {
      warnings: isPlain ? limitations.split('\n').filter(Boolean) : [],
      technicalNotes: isPlain ? record.technicalNotes : limitations,
      publishers: (record.publishers ?? []).filter((p: Json) => p.name && !makers.has(p.url)),
      madeFrom: links.filter((l) => l.downstream === alias).map((l) => String(l.upstream)),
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
}

/** Names one read of a table: the table, the columns and, if only some were asked for, the rows. */
export function tableKey(tableName: string, columns?: string[], { year, questions }: RowChoice = {}): string {
  const key = columns && columns.length > 0 ? `${tableName}::${columns.join(',')}` : tableName;
  return [key, ...(year === undefined ? [] : [year]), ...(questions ? [questions.join(',')] : [])].join('::');
}
