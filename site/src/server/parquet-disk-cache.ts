import { createHash, randomBytes, timingSafeEqual } from 'node:crypto';
import { lstat, mkdir, readdir, readFile, rename, stat, unlink, writeFile } from 'node:fs/promises';
import path from 'node:path';

export interface ParquetByteCache {
  get(releaseId: string, sha256: string): Promise<ArrayBuffer | null>;
  put(releaseId: string, sha256: string, bytes: ArrayBuffer): Promise<void>;
}

export interface DiskParquetCacheOptions {
  maxEntries?: number;
  maxTotalBytes?: number;
}

const DEFAULT_MAX_ENTRIES = 256;
const DEFAULT_MAX_TOTAL_BYTES = 512 * 1024 * 1024;
const SAFE_RELEASE_ID_RE = /^[a-zA-Z0-9._-]{1,128}$/;
const SHA256_HEX_RE = /^[0-9a-f]{64}$/i;

export function verifySha256Hex(bytes: ArrayBuffer, expectedHex: string): boolean {
  if (!SHA256_HEX_RE.test(expectedHex)) {
    return false;
  }
  const actual = createHash('sha256').update(Buffer.from(bytes)).digest();
  const expected = Buffer.from(expectedHex, 'hex');
  return actual.length === expected.length && timingSafeEqual(actual, expected);
}

function bufferToArrayBuffer(buf: Buffer): ArrayBuffer {
  return buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength) as ArrayBuffer;
}

function isEnoent(error: unknown): boolean {
  return typeof error === 'object' && error !== null && (error as { code?: unknown }).code === 'ENOENT';
}

async function listCachedParquetFiles(
  rootDir: string,
): Promise<Array<{ filePath: string; size: number; mtimeMs: number }>> {
  const entries = await readdir(rootDir, { withFileTypes: true }).catch(() => []);
  const files: Array<{ filePath: string; size: number; mtimeMs: number }> = [];
  for (const entry of entries) {
    if (!entry.isDirectory()) continue;
    const subDir = path.join(rootDir, entry.name);
    const subEntries = await readdir(subDir, { withFileTypes: true }).catch(() => []);
    for (const sub of subEntries) {
      if (!sub.isFile() || !sub.name.endsWith('.parquet')) continue;
      const filePath = path.join(subDir, sub.name);
      const info = await stat(filePath).catch(() => null);
      if (info) {
        files.push({ filePath, size: info.size, mtimeMs: info.mtimeMs });
      }
    }
  }
  return files;
}

async function pruneIfNeeded(
  rootDir: string,
  excludePath: string,
  maxEntries: number,
  maxTotalBytes: number,
): Promise<void> {
  const files = await listCachedParquetFiles(rootDir);
  let totalEntries = files.length;
  let totalBytes = files.reduce((sum, f) => sum + f.size, 0);
  if (totalEntries <= maxEntries && totalBytes <= maxTotalBytes) {
    return;
  }
  const candidates = files
    .filter((f) => f.filePath !== excludePath)
    .sort((a, b) => a.mtimeMs - b.mtimeMs);
  for (const candidate of candidates) {
    if (totalEntries <= maxEntries && totalBytes <= maxTotalBytes) {
      break;
    }
    await unlink(candidate.filePath).catch(() => {});
    totalEntries -= 1;
    totalBytes -= candidate.size;
  }
}

export function createDiskParquetCache(
  cacheDir: string,
  options?: DiskParquetCacheOptions,
): ParquetByteCache {
  const trimmed = cacheDir.trim();
  if (!trimmed) {
    return {
      get: async () => null,
      put: async () => {},
    };
  }
  const rootDir = path.resolve(trimmed);
  const maxEntries = Math.max(1, options?.maxEntries ?? DEFAULT_MAX_ENTRIES);
  const maxTotalBytes = Math.max(1, options?.maxTotalBytes ?? DEFAULT_MAX_TOTAL_BYTES);

  const resolveEntryPath = (releaseId: string, sha256: string): string | null => {
    if (
      releaseId === '.' ||
      releaseId === '..' ||
      releaseId.includes('..') ||
      !SAFE_RELEASE_ID_RE.test(releaseId) ||
      !SHA256_HEX_RE.test(sha256)
    ) {
      return null;
    }
    const target = path.resolve(rootDir, releaseId, `${sha256.toLowerCase()}.parquet`);
    const rel = path.relative(rootDir, target);
    if (!rel || rel.startsWith('..') || path.isAbsolute(rel)) {
      return null;
    }
    return target;
  };

  return {
    async get(releaseId: string, sha256: string): Promise<ArrayBuffer | null> {
      const target = resolveEntryPath(releaseId, sha256);
      if (!target) {
        return null;
      }
      try {
        const info = await lstat(target);
        if (info.isSymbolicLink() || !info.isFile()) {
          return null;
        }
      } catch (error) {
        if (isEnoent(error)) {
          return null;
        }
        throw error;
      }
      let raw: Buffer;
      try {
        raw = await readFile(target);
      } catch (error) {
        if (isEnoent(error)) {
          return null;
        }
        throw error;
      }
      const bytes = bufferToArrayBuffer(raw);
      if (!verifySha256Hex(bytes, sha256)) {
        await unlink(target).catch(() => {});
        return null;
      }
      return bytes;
    },

    async put(releaseId: string, sha256: string, bytes: ArrayBuffer): Promise<void> {
      const target = resolveEntryPath(releaseId, sha256);
      if (!target || !verifySha256Hex(bytes, sha256)) {
        return;
      }
      await mkdir(path.dirname(target), { recursive: true });
      const tmp = `${target}.${process.pid}.${randomBytes(6).toString('hex')}.tmp`;
      try {
        await writeFile(tmp, Buffer.from(bytes), { flag: 'wx' });
        await rename(tmp, target);
      } catch (error) {
        await unlink(tmp).catch(() => {});
        throw error;
      }
      await pruneIfNeeded(rootDir, target, maxEntries, maxTotalBytes).catch(() => {});
    },
  };
}
