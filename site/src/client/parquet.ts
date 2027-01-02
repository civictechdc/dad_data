// Reads a table's Parquet file in the browser, for people without a tool that opens one.
import { trackDataPerf } from './telemetry';

export type Row = Record<string, unknown>;

interface TableFile {
  url: string;
  sizeBytes: number;
}

/** Some rows of a table, and whether they are its first ones or its last. */
export interface SampleRows {
  end: 'first' | 'last';
  rows: Row[];
}

/** Exported for its test. */
export function fullerEnd(first: Row[], last: Row[]): SampleRows {
  return filledCells(last) > filledCells(first) ? { end: 'last', rows: last } : { end: 'first', rows: first };
}

/** True when any row has at least one blank cell (`null`, `undefined`, or `''`). */
export function hasBlank(rows: Row[]): boolean {
  return rows.some((row) => Object.values(row).some((v) => cellText(v) === ''));
}

const filledCells = (rows: Row[]) => rows.reduce((sum, row) => sum + Object.values(row).filter((v) => cellText(v) !== '').length, 0);

export type ReadPart = (start: number, end: number) => Promise<Row[]>;
export type FileOpener = (file: TableFile) => Promise<{ total: number; read: ReadPart }>;

export interface ReadSampleOptions {
  /** Only read the opening rows (for example, when this file is just the first shard of a multi-file table). */
  onlyFirst?: boolean;
  /** Optional reader seam for unit tests; defaults to opening the Parquet URL with hyparquet. */
  open?: FileOpener;
}

/**
 * What a table looks like: its first or its last `count` rows, whichever have more values. Most tables start with their
 * oldest election, for which many columns are empty, so their first rows would look as if the table held next to nothing.
 * Skips reading the tail when the opening rows already have no blank cells or `onlyFirst` is set.
 */
export const readSample = (file: TableFile, count: number, options: ReadSampleOptions = {}): Promise<SampleRows> =>
  readFile(
    file,
    'parquet_preview',
    async (read, total) => {
      if (total <= 0 || count <= 0) return { end: 'first', rows: [] };
      const first = await read(0, Math.min(count, total));
      if (options.onlyFirst || total <= count || !hasBlank(first)) {
        return { end: 'first', rows: first };
      }
      const last = await read(total - count, total);
      return fullerEnd(first, last);
    },
    options.open,
  );

/** All rows of a table. */
export const readRows = (file: TableFile, open?: FileOpener): Promise<Row[]> =>
  readFile(file, 'parquet_export', (read, total) => read(0, total), open);

type Surface = 'parquet_preview' | 'parquet_export';

async function openParquet(file: TableFile): Promise<{ total: number; read: ReadPart }> {
  // The readers are big, so they load only when someone needs them.
  const [{ asyncBufferFromUrl, cachedAsyncBuffer, parquetMetadataAsync, parquetReadObjects }, { compressors }] = await Promise.all([
    import('hyparquet'),
    import('hyparquet-compressors'),
  ]);
  const buffer = cachedAsyncBuffer(await asyncBufferFromUrl({ url: file.url, byteLength: file.sizeBytes }));
  const metadata = await parquetMetadataAsync(buffer);
  const read: ReadPart = async (rowStart, rowEnd) =>
    (await parquetReadObjects({ file: buffer, metadata, compressors, rowStart, rowEnd })) as Row[];
  return { total: Number(metadata.num_rows), read };
}

/** Opens the file and asks the server only for the parts of it that are needed, each one once. */
async function readFile<T>(
  file: TableFile,
  surface: Surface,
  use: (read: ReadPart, total: number) => Promise<T>,
  open: FileOpener = openParquet,
): Promise<T> {
  const startedAt = typeof performance !== 'undefined' ? performance.now() : 0;
  try {
    const { read, total } = await open(file);
    const result = await use(read, total);
    trackDataPerf({
      surface,
      engine_path: 'hyparquet',
      status: 'ok',
      latency_ms: typeof performance !== 'undefined' ? Math.max(0, Math.round(performance.now() - startedAt)) : 0,
      bytes: file.sizeBytes,
    });
    return result;
  } catch (error) {
    trackDataPerf({
      surface,
      engine_path: 'hyparquet',
      status: 'error',
      latency_ms: typeof performance !== 'undefined' ? Math.max(0, Math.round(performance.now() - startedAt)) : 0,
      bytes: file.sizeBytes,
    });
    throw error;
  }
}

/** One value as text. An empty value is an empty text. */
export function cellText(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (value instanceof Date) return value.toISOString().replace('T00:00:00.000Z', '');
  if (typeof value === 'object') return JSON.stringify(value, (_, v) => (typeof v === 'bigint' ? Number(v) : v));
  return String(value);
}

export function toCsv(columns: string[], rows: Row[]): string {
  const quoted = (text: string) => (/[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text);
  return [columns, ...rows.map((row) => columns.map((c) => cellText(row[c])))]
    .map((cells) => cells.map(quoted).join(','))
    .join('\r\n');
}
