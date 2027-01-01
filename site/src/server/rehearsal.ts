// Reads a release that isn't online yet, from the folder that `publish.py` rehearses it in.
import { existsSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import path from 'node:path';

const fileOf = (dir: string, url: string) => path.join(dir, decodeURIComponent(new URL(url).pathname));

/**
 * A file in the folder stands in for the public file at the same address, and everything else comes from online. The
 * folder must name its release, or the tests would quietly read the one that is live.
 */
export function rehearsalFetch(dir: string, pointerUrl: string, online: typeof fetch = fetch): typeof fetch {
  if (!existsSync(fileOf(dir, pointerUrl))) {
    throw new Error(`There is no rehearsed release in ${path.resolve(dir)}. Run "uv run python publish.py" first.`);
  }
  const { origin } = new URL(pointerUrl);
  return async (input, init) => {
    const url = input instanceof Request ? input.url : String(input);
    const file = new URL(url).origin === origin ? fileOf(dir, url) : null;
    return file && existsSync(file) ? new Response(await readFile(file)) : online(input, init);
  };
}
