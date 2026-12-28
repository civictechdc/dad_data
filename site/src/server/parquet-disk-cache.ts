// Node-only content-addressed Parquet byte cache with strict SHA-256 verification,
// symlink-safe containment, atomic writes, and bounded mtime eviction.
import { createHash, randomBytes, timingSafeEqual } from 'node:crypto';
import { constants as fsConstants } from 'node:fs';
import { lstat, mkdir, open, readdir, realpath, rename, unlink, writeFile } from 'node:fs/promises';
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
const READ_NOFOLLOW_FLAGS =
  fsConstants.O_RDONLY | (fsConstants.O_NOFOLLOW ?? 0) | (fsConstants.O_NONBLOCK ?? 0);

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

function errorCode(error: unknown): string | undefined {
  return typeof error === 'object' && error !== null && typeof (error as { code?: unknown }).code === 'string'
    ? (error as { code: string }).code
    : undefined;
}

function isMissingOrSymlinkOpenError(error: unknown): boolean {
  const code = errorCode(error);
  return code === 'ENOENT' || code === 'ELOOP' || code === 'ENOTDIR';
}

async function listCachedParquetFiles(
  rootDir: string,
): Promise<Array<{ filePath: string; size: number; mtimeMs: number }>> {
  const entries = await readdir(rootDir, { withFileTypes: true }).catch(() => []);
  const files: Array<{ filePath: string; size: number; mtimeMs: number }> = [];
  for (const entry of entries) {
    if (!entry.isDirectory() || entry.isSymbolicLink()) continue;
    const subDir = path.join(rootDir, entry.name);
    const subEntries = await readdir(subDir, { withFileTypes: true }).catch(() => []);
    for (const sub of subEntries) {
      if (!sub.isFile() || sub.isSymbolicLink() || !sub.name.endsWith('.parquet')) continue;
      const filePath = path.join(subDir, sub.name);
      const info = await lstat(filePath).catch(() => null);
      if (info && info.isFile() && !info.isSymbolicLink()) {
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

  const resolveEntry = (releaseId: string, sha256: string): { releaseDir: string; target: string } | null => {
    if (
      releaseId === '.' ||
      releaseId === '..' ||
      releaseId.includes('..') ||
      !SAFE_RELEASE_ID_RE.test(releaseId) ||
      !SHA256_HEX_RE.test(sha256)
    ) {
      return null;
    }
    const releaseDir = path.resolve(rootDir, releaseId);
    const target = path.resolve(releaseDir, `${sha256.toLowerCase()}.parquet`);
    const rel = path.relative(rootDir, target);
    if (!rel || rel.startsWith('..') || path.isAbsolute(rel)) {
      return null;
    }
    return { releaseDir, target };
  };

  /** Verifies `<rootDir>/<releaseId>` is a real non-symlink child directory of `realpath(rootDir)`. */
  const verifyReleaseDirContained = async (releaseDir: string, releaseId: string): Promise<boolean> => {
    let dirInfo;
    try {
      dirInfo = await lstat(releaseDir);
    } catch (error) {
      if (errorCode(error) === 'ENOENT') return false;
      throw error;
    }
    if (dirInfo.isSymbolicLink() || !dirInfo.isDirectory()) {
      return false;
    }
    let realRoot: string;
    let realRelease: string;
    try {
      [realRoot, realRelease] = await Promise.all([realpath(rootDir), realpath(releaseDir)]);
    } catch (error) {
      if (errorCode(error) === 'ENOENT') return false;
      throw error;
    }
    return path.relative(realRoot, realRelease) === releaseId;
  };

  return {
    async get(releaseId: string, sha256: string): Promise<ArrayBuffer | null> {
      const entry = resolveEntry(releaseId, sha256);
      if (!entry || !(await verifyReleaseDirContained(entry.releaseDir, releaseId))) {
        return null;
      }
      let fh;
      try {
        fh = await open(entry.target, READ_NOFOLLOW_FLAGS);
      } catch (error) {
        if (isMissingOrSymlinkOpenError(error)) {
          return null;
        }
        throw error;
      }
      let raw: Buffer;
      try {
        const info = await fh.stat();
        if (!info.isFile()) {
          return null;
        }
        raw = await fh.readFile();
      } finally {
        await fh.close();
      }
      const bytes = bufferToArrayBuffer(raw);
      if (!verifySha256Hex(bytes, sha256)) {
        if (await verifyReleaseDirContained(entry.releaseDir, releaseId)) {
          await unlink(entry.target).catch(() => {});
        }
        return null;
      }
      return bytes;
    },

    async put(releaseId: string, sha256: string, bytes: ArrayBuffer): Promise<void> {
      const entry = resolveEntry(releaseId, sha256);
      if (!entry || !verifySha256Hex(bytes, sha256)) {
        return;
      }
      await mkdir(rootDir, { recursive: true });
      try {
        await mkdir(entry.releaseDir);
      } catch (error) {
        if (errorCode(error) !== 'EEXIST') {
          throw error;
        }
      }
      if (!(await verifyReleaseDirContained(entry.releaseDir, releaseId))) {
        return;
      }
      const tmp = `${entry.target}.${process.pid}.${randomBytes(6).toString('hex')}.tmp`;
      try {
        await writeFile(tmp, Buffer.from(bytes), { flag: 'wx' });
        await rename(tmp, entry.target);
      } catch (error) {
        await unlink(tmp).catch(() => {});
        throw error;
      }
      await pruneIfNeeded(rootDir, entry.target, maxEntries, maxTotalBytes).catch(() => {});
    },
  };
}
