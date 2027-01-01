// Exposes post-release manual reviews overlaid from `answers/assets/doubtful_numbers.csv`
// that are not yet present in the live release's `survey-unusual-numbers` Parquet table (Decision A5 / B12).
// Serves both JSON (/api/post-release-reviews.json) and CSV (/api/post-release-reviews.csv) with static parity.

import { cleanNumeric, str, toCsv } from './analytics.js';
import { loadAllDoubtful, parseDoubtful, type DoubtfulNumber } from './doubtful-numbers.js';
import { getDdkCatalog, loadDoubtfulRows, loadOptionalParquetTable } from './sources.js';

export interface PostReleaseReviewRecord {
  readonly year: number;
  readonly stateAbbr: string;
  readonly level: 'office' | 'state';
  readonly eavsRowId: string | null;
  readonly question: string;
  readonly number: number;
  readonly reason: 'checked_one_by_one';
  readonly evidence: string;
}

export interface PostReleaseReviewsPayload {
  readonly releaseId: string;
  readonly count: number;
  readonly jsonPath: string;
  readonly csvPath: string;
  readonly rows: readonly PostReleaseReviewRecord[];
}

export interface PostReleaseReviewsMeta {
  readonly count: number;
  readonly jsonPath: string;
  readonly csvPath: string;
}

export const POST_RELEASE_JSON_PATH = '/api/post-release-reviews.json';
export const POST_RELEASE_CSV_PATH = '/api/post-release-reviews.csv';

export const postReleaseCellKey = (r: {
  Year?: unknown;
  State_Abbr?: unknown;
  level?: unknown;
  eavs_row_id?: unknown;
  question?: unknown;
}): string => [r.Year, r.State_Abbr, r.level, r.eavs_row_id ?? '', r.question].join('|');

const reviewCellKey = postReleaseCellKey;

const PUBLISHED_UNUSUAL_COLUMNS = ['Year', 'State_Abbr', 'level', 'eavs_row_id', 'question', 'number', 'evidence'];

/**
 * Computes which curated `doubtful_numbers.csv` rows were added or updated after the
 * published `survey-unusual-numbers` release table was built.
 */
export function diffPostReleaseReviews(
  published: readonly Record<string, unknown>[],
  reviewed: readonly DoubtfulNumber[],
): PostReleaseReviewRecord[] {
  const publishedKeys = new Map<string, { evidence: string; number: number | null }>();
  for (const row of published) {
    publishedKeys.set(reviewCellKey(row), { evidence: str(row.evidence), number: cleanNumeric(row.number) });
  }
  const overlaid: PostReleaseReviewRecord[] = [];
  for (const note of reviewed) {
    const cell = reviewCellKey(note);
    const existing = publishedKeys.get(cell);
    if (existing !== undefined) {
      // Match mergeDoubtful: skip when published has a different count or identical evidence.
      if (existing.number !== null && existing.number !== note.number) continue;
      if (existing.evidence === note.evidence) continue;
    }
    overlaid.push({
      year: note.Year,
      stateAbbr: note.State_Abbr,
      level: note.level,
      eavsRowId: note.eavs_row_id,
      question: note.question,
      number: note.number,
      reason: note.reason,
      evidence: note.evidence,
    });
  }
  return overlaid.sort(
    (a, b) =>
      b.year - a.year ||
      a.stateAbbr.localeCompare(b.stateAbbr) ||
      (a.eavsRowId ?? '').localeCompare(b.eavsRowId ?? '') ||
      a.question.localeCompare(b.question),
  );
}

/** Formats post-release manual reviews as a formula-safe downloadable CSV. */
export function formatPostReleaseReviewsCsv(rows: readonly PostReleaseReviewRecord[]): string {
  const headers = [
    'Year',
    'State_Abbr',
    'level',
    'eavs_row_id',
    'question',
    'number',
    'reason',
    'evidence',
  ];
  return toCsv(
    headers,
    rows.map((r) => [
      r.year,
      r.stateAbbr,
      r.level,
      r.eavsRowId ?? '',
      r.question,
      r.number,
      r.reason,
      r.evidence,
    ]),
  );
}

const cachedPostReleaseKeys = new WeakMap<Record<string, unknown>[], ReadonlySet<string>>();

/**
 * Shared unfiltered `survey-unusual-numbers` vs `matchingNotes`-verified `doubtful_numbers.csv` diff.
 * Used identically by `unusual-numbers.ts` (for `_postRelease` badges) and `/api/post-release-reviews.{json,csv}`.
 */
export async function loadPostReleaseReviewKeys(
  loadOptional: typeof loadOptionalParquetTable = loadOptionalParquetTable,
  loadVerifiedDoubtful: () => Promise<readonly DoubtfulNumber[]> = loadAllDoubtful,
): Promise<ReadonlySet<string>> {
  const published = await loadOptional('survey-unusual-numbers', PUBLISHED_UNUSUAL_COLUMNS);
  const cached = cachedPostReleaseKeys.get(published);
  if (cached && loadVerifiedDoubtful === loadAllDoubtful) return cached;
  const reviewed = await loadVerifiedDoubtful();
  const keys = new Set(
    diffPostReleaseReviews(published, reviewed).map((r) =>
      postReleaseCellKey({ Year: r.year, State_Abbr: r.stateAbbr, level: r.level, eavs_row_id: r.eavsRowId, question: r.question }),
    ),
  );
  if (loadVerifiedDoubtful === loadAllDoubtful) cachedPostReleaseKeys.set(published, keys);
  return keys;
}

/** Builds the live/static JSON payload of post-release manual reviews not in the published table. */
export async function buildPostReleaseReviewsPayload(
  loadOptional: typeof loadOptionalParquetTable = loadOptionalParquetTable,
  loadDoubtful?: typeof loadDoubtfulRows,
): Promise<PostReleaseReviewsPayload> {
  const [catalog, published, reviewed] = await Promise.all([
    getDdkCatalog().catch(() => ({ activeReleaseId: 'unknown' })),
    loadOptional('survey-unusual-numbers', PUBLISHED_UNUSUAL_COLUMNS),
    loadDoubtful ? Promise.resolve(parseDoubtful(loadDoubtful())) : loadAllDoubtful(),
  ]);
  const rows = diffPostReleaseReviews(published, reviewed);
  return {
    releaseId: catalog.activeReleaseId,
    count: rows.length,
    jsonPath: POST_RELEASE_JSON_PATH,
    csvPath: POST_RELEASE_CSV_PATH,
    rows,
  };
}

/** Lightweight metadata badge for UnusualBox and MethodPage when post-release reviews overlay the release. */
export function postReleaseMeta(count: number): PostReleaseReviewsMeta | undefined {
  if (count <= 0) return undefined;
  return {
    count,
    jsonPath: POST_RELEASE_JSON_PATH,
    csvPath: POST_RELEASE_CSV_PATH,
  };
}

export async function getPostReleaseReviews(): Promise<PostReleaseReviewsPayload> {
  return buildPostReleaseReviewsPayload();
}

export async function exportPostReleaseReviewsCsv(
  buildPayload: () => Promise<PostReleaseReviewsPayload> = buildPostReleaseReviewsPayload,
): Promise<{ filename: string; csv: string }> {
  const payload = await buildPayload();
  const safeReleaseId = payload.releaseId.replace(/[^a-zA-Z0-9._-]/g, '').slice(0, 12) || 'unknown';
  return {
    filename: `data-and-democracy_post-release-reviews_${safeReleaseId}.csv`,
    csv: formatPostReleaseReviewsCsv(payload.rows),
  };
}
