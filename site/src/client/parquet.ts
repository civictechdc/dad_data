// Reads a table's Parquet file in the browser, for people without a tool that opens one.
export type Row = Record<string, unknown>;

interface TableFile {
  url: string;
  sizeBytes: number;
}

/** The first `count` rows, or all of them. Asks the server only for the parts of the file it needs. */
export async function readRows(file: TableFile, count?: number): Promise<Row[]> {
  // The readers are big, so they load only when someone needs them.
  const [{ asyncBufferFromUrl, parquetReadObjects }, { compressors }] = await Promise.all([
    import('hyparquet'),
    import('hyparquet-compressors'),
  ]);
  const buffer = await asyncBufferFromUrl({ url: file.url, byteLength: file.sizeBytes });
  return parquetReadObjects({ file: buffer, compressors, rowEnd: count }) as Promise<Row[]>;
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
