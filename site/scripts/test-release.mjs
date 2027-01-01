/**
 * Runs the website's live tests against a rehearsed release and records tested.json on success.
 *
 *   npm --prefix site run test:release
 */
import { spawnSync } from 'node:child_process';
import {
  closeSync,
  constants as fsConstants,
  fstatSync,
  lstatSync,
  openSync,
  readFileSync,
  realpathSync,
  renameSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs';
import path from 'node:path';

const HEX64_RE = /^[0-9a-f]{64}$/;
const UTC_ISO_RE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$/;
const POINTER_SEGMENTS = ['ddk-catalogs', 'eavs-clc', 'current.json'];

function fail(message) {
  throw new Error(message);
}

function isValidUtcIso(value) {
  if (typeof value !== 'string' || !UTC_ISO_RE.test(value)) return false;
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return false;
  return parsed.toISOString().replace(/\.\d{3}Z$/, 'Z') === value;
}

function unlinkRegularIfPresent(realRoot, relName) {
  const target = path.join(realRoot, relName);
  let st;
  try {
    st = lstatSync(target);
  } catch (error) {
    if (error && typeof error === 'object' && error.code === 'ENOENT') return;
    throw error;
  }
  if (st.isSymbolicLink() || !st.isFile()) {
    fail(`Refusing non-regular file at ${target}`);
  }
  unlinkSync(target);
}

function readContainedRegularFile(realRoot, relSegments) {
  let current = realRoot;
  for (const segment of relSegments) {
    current = path.join(current, segment);
    let st;
    try {
      st = lstatSync(current);
    } catch (error) {
      const code = error && typeof error === 'object' ? error.code : undefined;
      fail(`Missing required rehearsal file: ${current}${code ? ` (${code})` : ''}`);
    }
    if (st.isSymbolicLink()) {
      fail(`Refusing symlink in rehearsal path: ${current}`);
    }
  }
  const realTarget = realpathSync(current);
  const rel = path.relative(realRoot, realTarget);
  if (!rel || rel.startsWith('..') || path.isAbsolute(rel)) {
    fail(`Refusing rehearsal file outside root: ${current}`);
  }
  const flags = fsConstants.O_RDONLY | (fsConstants.O_NOFOLLOW ?? 0) | (fsConstants.O_NONBLOCK ?? 0);
  const fd = openSync(realTarget, flags);
  try {
    if (!fstatSync(fd).isFile()) {
      fail(`Refusing non-regular rehearsal file: ${current}`);
    }
    return readFileSync(fd, 'utf8');
  } finally {
    closeSync(fd);
  }
}

function readAndVerifyRehearsal(realRoot) {
  const rehearsedRaw = readContainedRegularFile(realRoot, ['rehearsed.json']);
  let rehearsed;
  try {
    rehearsed = JSON.parse(rehearsedRaw);
  } catch {
    fail('rehearsed.json is not valid JSON');
  }
  if (typeof rehearsed !== 'object' || rehearsed === null || Array.isArray(rehearsed)) {
    fail('rehearsed.json must be a JSON object');
  }
  const keys = Object.keys(rehearsed).sort();
  if (keys.join(',') !== 'observed_at,prior_release_id,release_id') {
    fail('rehearsed.json must contain release_id, observed_at, and prior_release_id');
  }
  if (typeof rehearsed.release_id !== 'string' || !HEX64_RE.test(rehearsed.release_id)) {
    fail('rehearsed.json has invalid release_id');
  }
  if (!isValidUtcIso(rehearsed.observed_at)) {
    fail('rehearsed.json has invalid observed_at');
  }
  if (typeof rehearsed.prior_release_id !== 'string' || !HEX64_RE.test(rehearsed.prior_release_id)) {
    fail('rehearsed.json has invalid prior_release_id');
  }

  const pointerRaw = readContainedRegularFile(realRoot, POINTER_SEGMENTS);
  let pointer;
  try {
    pointer = JSON.parse(pointerRaw);
  } catch {
    fail('ddk-catalogs/eavs-clc/current.json is not valid JSON');
  }
  if (typeof pointer !== 'object' || pointer === null || Array.isArray(pointer)) {
    fail('ddk-catalogs/eavs-clc/current.json must be a JSON object');
  }
  if (pointer.release_id !== rehearsed.release_id) {
    fail(
      `rehearsed.json release_id (${rehearsed.release_id}) does not match current.json (${String(pointer.release_id)})`,
    );
  }
  return { rehearsedRaw, releaseId: rehearsed.release_id };
}

function writeTestingFile(testingPath, content) {
  const flags =
    fsConstants.O_WRONLY | fsConstants.O_CREAT | fsConstants.O_EXCL | (fsConstants.O_NOFOLLOW ?? 0);
  const fd = openSync(testingPath, flags, 0o644);
  try {
    writeFileSync(fd, content, 'utf8');
  } finally {
    closeSync(fd);
  }
}

function runLiveTests(env) {
  const npmExecPath = process.env.npm_execpath?.trim();
  if (npmExecPath && /\.(?:c|m)?js$/i.test(npmExecPath)) {
    return spawnSync(process.execPath, [npmExecPath, 'run', 'test:live'], {
      env,
      stdio: 'inherit',
    });
  }
  const isWin = process.platform === 'win32';
  return spawnSync(isWin ? 'npm.cmd' : 'npm', ['run', 'test:live'], {
    env,
    stdio: 'inherit',
    shell: isWin,
  });
}

function main() {
  const rehearsalDir = process.env.DAD_REHEARSAL_DIR?.trim() || '../out/rehearsal';
  let rootStat;
  try {
    rootStat = lstatSync(rehearsalDir);
  } catch (error) {
    const code = error && typeof error === 'object' ? error.code : undefined;
    fail(`Missing rehearsal directory: ${rehearsalDir}${code ? ` (${code})` : ''}`);
  }
  if (rootStat.isSymbolicLink() || !rootStat.isDirectory()) {
    fail(`Rehearsal path must be a non-symlink directory: ${rehearsalDir}`);
  }
  const realRoot = realpathSync(rehearsalDir);

  unlinkRegularIfPresent(realRoot, 'tested.json');
  unlinkRegularIfPresent(realRoot, 'testing.json');

  const initial = readAndVerifyRehearsal(realRoot);
  const testingPath = path.join(realRoot, 'testing.json');
  const testedPath = path.join(realRoot, 'tested.json');

  try {
    const result = runLiveTests({ ...process.env, DAD_REHEARSAL_DIR: rehearsalDir });
    if (result.error) {
      fail(`Failed to run npm run test:live: ${result.error.message}`);
    }
    if (result.status !== 0) {
      process.exitCode = result.status ?? 1;
      return;
    }
    const after = readAndVerifyRehearsal(realRoot);
    if (after.rehearsedRaw !== initial.rehearsedRaw || after.releaseId !== initial.releaseId) {
      fail('Rehearsal changed while website tests were running');
    }
    unlinkRegularIfPresent(realRoot, 'tested.json');
    unlinkRegularIfPresent(realRoot, 'testing.json');
    writeTestingFile(testingPath, after.rehearsedRaw);
    renameSync(testingPath, testedPath);
  } finally {
    try {
      const st = lstatSync(testingPath);
      if (!st.isSymbolicLink() && st.isFile()) {
        unlinkSync(testingPath);
      }
    } catch {
      // Already renamed to tested.json or never created.
    }
  }
}

try {
  main();
} catch (error) {
  console.error(error instanceof Error ? error.message : String(error));
  process.exitCode = 1;
}
