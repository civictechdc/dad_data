// Reads a release that isn't online yet, from the folder that `publish.py` rehearses it in.
import {
  closeSync,
  constants as fsConstants,
  fstatSync,
  lstatSync,
  openSync,
  realpathSync,
  statSync,
} from 'node:fs';
import { lstat, open, realpath } from 'node:fs/promises';
import path from 'node:path';

const READ_NOFOLLOW_FLAGS =
  fsConstants.O_RDONLY | (fsConstants.O_NOFOLLOW ?? 0) | (fsConstants.O_NONBLOCK ?? 0);

function errorCode(error: unknown): string | undefined {
  return typeof error === 'object' && error !== null && typeof (error as { code?: unknown }).code === 'string'
    ? (error as { code: string }).code
    : undefined;
}

function isStrictlyContained(realRoot: string, target: string): boolean {
  const rel = path.relative(realRoot, target);
  return rel !== '' && !rel.startsWith('..') && !path.isAbsolute(rel);
}

function parseUrl(rawUrl: string): URL {
  try {
    return new URL(rawUrl);
  } catch {
    throw new Error(`Invalid rehearsal URL: ${rawUrl}`);
  }
}

function extractRawPath(rawUrl: string): string {
  const trimmed = rawUrl.trim();
  const schemeEnd = trimmed.indexOf('://');
  if (schemeEnd === -1) {
    return '/';
  }
  const beforeQuery = trimmed.slice(schemeEnd + 3).split(/[?#]/, 1)[0] ?? '';
  const pathStart = beforeQuery.indexOf('/');
  return pathStart === -1 ? '/' : beforeQuery.slice(pathStart);
}

function resolveCandidate(realRoot: string, rawUrl: string, parsed: URL): string | null {
  if (parsed.search !== '') {
    throw new Error(`Refusing rehearsal URL with query string: ${rawUrl}`);
  }
  if (rawUrl.includes('\\') || /[\x00-\x1f\x7f]/.test(rawUrl)) {
    throw new Error(`Refusing rehearsal URL with unsafe characters: ${rawUrl}`);
  }
  // Inspect the raw URL path before WHATWG URL normalization collapses dot segments like `/%2e%2e/`.
  const rawPath = extractRawPath(rawUrl);
  const trimmedRawPath = rawPath.startsWith('/') ? rawPath.slice(1) : rawPath;
  if (trimmedRawPath === '') {
    return null;
  }
  const rawSegments = trimmedRawPath.split('/');
  const segments: string[] = [];
  let hasEmptySegment = false;
  for (const rawSegment of rawSegments) {
    if (rawSegment === '') {
      hasEmptySegment = true;
      continue;
    }
    let decoded: string;
    try {
      decoded = decodeURIComponent(rawSegment);
    } catch {
      throw new Error(`Refusing rehearsal URL with malformed percent-encoding: ${rawUrl}`);
    }
    if (
      decoded === '.' ||
      decoded === '..' ||
      decoded.includes('/') ||
      decoded.includes('\\') ||
      decoded.includes('\0')
    ) {
      throw new Error(`Refusing unsafe rehearsal URL path: ${rawUrl}`);
    }
    segments.push(decoded);
  }
  if (hasEmptySegment || segments.length === 0) {
    return null;
  }
  const candidate = path.resolve(realRoot, ...segments);
  if (!isStrictlyContained(realRoot, candidate)) {
    throw new Error(`Refusing rehearsal path outside root: ${rawUrl}`);
  }
  return candidate;
}

function assertNoSymlinkEscapeSync(realRoot: string, candidate: string, rawUrl: string): void {
  try {
    if (lstatSync(candidate).isSymbolicLink()) {
      throw new Error(`Refusing symlink in rehearsal path: ${rawUrl}`);
    }
  } catch (error) {
    const code = errorCode(error);
    if (code !== 'ENOENT' && code !== 'ENOTDIR') {
      throw error;
    }
  }
  let current = path.dirname(candidate);
  while (current !== realRoot && isStrictlyContained(realRoot, current)) {
    try {
      if (lstatSync(current).isSymbolicLink()) {
        let realAncestor: string | null = null;
        try {
          realAncestor = realpathSync(current);
        } catch {
          realAncestor = null;
        }
        if (!realAncestor || !isStrictlyContained(realRoot, realAncestor)) {
          throw new Error(`Refusing symlinked directory outside rehearsal root: ${rawUrl}`);
        }
      }
    } catch (error) {
      const code = errorCode(error);
      if (code !== 'ENOENT' && code !== 'ENOTDIR') {
        throw error;
      }
    }
    const parent = path.dirname(current);
    if (parent === current) break;
    current = parent;
  }
}

async function assertNoSymlinkEscape(realRoot: string, candidate: string, rawUrl: string): Promise<void> {
  try {
    if ((await lstat(candidate)).isSymbolicLink()) {
      throw new Error(`Refusing symlink in rehearsal path: ${rawUrl}`);
    }
  } catch (error) {
    const code = errorCode(error);
    if (code !== 'ENOENT' && code !== 'ENOTDIR') {
      throw error;
    }
  }
  let current = path.dirname(candidate);
  while (current !== realRoot && isStrictlyContained(realRoot, current)) {
    try {
      if ((await lstat(current)).isSymbolicLink()) {
        const realAncestor = await realpath(current).catch(() => null);
        if (!realAncestor || !isStrictlyContained(realRoot, realAncestor)) {
          throw new Error(`Refusing symlinked directory outside rehearsal root: ${rawUrl}`);
        }
      }
    } catch (error) {
      const code = errorCode(error);
      if (code !== 'ENOENT' && code !== 'ENOTDIR') {
        throw error;
      }
    }
    const parent = path.dirname(current);
    if (parent === current) break;
    current = parent;
  }
}

function assertContainedRegularFileSync(
  realRoot: string,
  candidate: string,
  rawUrl: string,
  missingError: () => Error,
): void {
  let realTarget: string;
  try {
    realTarget = realpathSync(candidate);
  } catch (error) {
    const code = errorCode(error);
    if (code === 'ENOENT' || code === 'ENOTDIR') {
      assertNoSymlinkEscapeSync(realRoot, candidate, rawUrl);
      throw missingError();
    }
    if (code === 'ELOOP') {
      throw new Error(`Refusing symlink loop in rehearsal path: ${rawUrl}`);
    }
    throw error;
  }
  if (!isStrictlyContained(realRoot, realTarget)) {
    throw new Error(`Refusing to read rehearsal path outside root: ${rawUrl}`);
  }
  let fd: number;
  try {
    fd = openSync(realTarget, READ_NOFOLLOW_FLAGS);
  } catch (error) {
    const code = errorCode(error);
    if (code === 'ENOENT' || code === 'ENOTDIR' || code === 'EISDIR') {
      throw missingError();
    }
    if (code === 'ELOOP') {
      throw new Error(`Refusing symlink in rehearsal path: ${rawUrl}`);
    }
    throw error;
  }
  try {
    if (!fstatSync(fd).isFile()) {
      throw missingError();
    }
  } finally {
    closeSync(fd);
  }
}

async function readContainedFile(realRoot: string, candidate: string, rawUrl: string): Promise<ArrayBuffer | null> {
  let realTarget: string;
  try {
    realTarget = await realpath(candidate);
  } catch (error) {
    const code = errorCode(error);
    if (code === 'ENOENT' || code === 'ENOTDIR') {
      await assertNoSymlinkEscape(realRoot, candidate, rawUrl);
      return null;
    }
    if (code === 'ELOOP') {
      throw new Error(`Refusing symlink loop in rehearsal path: ${rawUrl}`);
    }
    throw error;
  }
  if (!isStrictlyContained(realRoot, realTarget)) {
    throw new Error(`Refusing to read rehearsal path outside root: ${rawUrl}`);
  }
  let fh;
  try {
    fh = await open(realTarget, READ_NOFOLLOW_FLAGS);
  } catch (error) {
    const code = errorCode(error);
    if (code === 'ENOENT' || code === 'ENOTDIR' || code === 'EISDIR') {
      return null;
    }
    if (code === 'ELOOP') {
      throw new Error(`Refusing symlink in rehearsal path: ${rawUrl}`);
    }
    throw error;
  }
  try {
    const info = await fh.stat();
    if (!info.isFile()) {
      if (info.isDirectory()) {
        return null;
      }
      throw new Error(`Refusing non-regular file in rehearsal path: ${rawUrl}`);
    }
    const raw = await fh.readFile();
    return raw.buffer.slice(raw.byteOffset, raw.byteOffset + raw.byteLength) as ArrayBuffer;
  } finally {
    await fh.close();
  }
}

/**
 * A file in the folder stands in for the public file at the same address, and everything else comes from online. The
 * folder must name its release, or the tests would quietly read the one that is live.
 */
export function rehearsalFetch(dir: string, pointerUrl: string, online: typeof fetch = fetch): typeof fetch {
  const trimmedDir = dir.trim();
  const resolvedDir = trimmedDir ? path.resolve(trimmedDir) : '';
  const missingReleaseError = () =>
    new Error(`There is no rehearsed release in ${resolvedDir || '(empty path)'}. Run "uv run python publish.py" first.`);

  if (!trimmedDir) {
    throw missingReleaseError();
  }
  let realRoot: string;
  try {
    realRoot = realpathSync(resolvedDir);
    if (!statSync(realRoot).isDirectory()) {
      throw missingReleaseError();
    }
  } catch (error) {
    const code = errorCode(error);
    if (code === 'ENOENT' || code === 'ENOTDIR') {
      throw missingReleaseError();
    }
    throw error;
  }

  const pointerParsed = parseUrl(pointerUrl);
  if (pointerParsed.protocol !== 'https:' && pointerParsed.protocol !== 'http:') {
    throw new Error(`Refusing non-HTTP rehearsal pointer URL: ${pointerUrl}`);
  }
  const pointerCandidate = resolveCandidate(realRoot, pointerUrl, pointerParsed);
  if (!pointerCandidate) {
    throw missingReleaseError();
  }
  assertContainedRegularFileSync(realRoot, pointerCandidate, pointerUrl, missingReleaseError);

  const { origin } = pointerParsed;
  return async (input, init) => {
    init?.signal?.throwIfAborted();
    if (input instanceof Request) {
      input.signal?.throwIfAborted();
    }
    const rawUrl = input instanceof Request ? input.url : input instanceof URL ? input.href : String(input);
    const parsed = parseUrl(rawUrl);
    if (parsed.origin !== origin) {
      return online(input, init);
    }
    const candidate = resolveCandidate(realRoot, rawUrl, parsed);
    if (!candidate) {
      return online(input, init);
    }
    const bytes = await readContainedFile(realRoot, candidate, rawUrl);
    init?.signal?.throwIfAborted();
    if (input instanceof Request) {
      input.signal?.throwIfAborted();
    }
    return bytes !== null ? new Response(bytes) : online(input, init);
  };
}
