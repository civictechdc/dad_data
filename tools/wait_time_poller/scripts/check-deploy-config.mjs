#!/usr/bin/env node
/**
 * Pre-deploy guard: refuses deployment if wrangler.jsonc still carries the
 * placeholder zero D1 database_id UUID (00000000-0000-0000-0000-000000000000).
 */
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const PLACEHOLDER_D1_DATABASE_ID = "00000000-0000-0000-0000-000000000000";
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function stripJsoncComments(raw) {
  let out = "";
  let inString = false;
  let escaped = false;
  for (let i = 0; i < raw.length; i += 1) {
    const ch = raw[i];
    const next = raw[i + 1];
    if (inString) {
      out += ch;
      if (escaped) escaped = false;
      else if (ch === "\\") escaped = true;
      else if (ch === '"') inString = false;
      continue;
    }
    if (ch === '"') {
      inString = true;
      out += ch;
      continue;
    }
    if (ch === "/" && next === "/") {
      i += 1;
      while (i + 1 < raw.length && raw[i + 1] !== "\n") i += 1;
      continue;
    }
    if (ch === "/" && next === "*") {
      i += 1;
      while (i + 1 < raw.length && !(raw[i + 1] === "*" && raw[i + 2] === "/")) i += 1;
      i += 2;
      continue;
    }
    out += ch;
  }
  return out;
}

const here = dirname(fileURLToPath(import.meta.url));
const configPath = resolve(here, "..", "wrangler.jsonc");
const parsed = JSON.parse(stripJsoncComments(readFileSync(configPath, "utf8")));
const dbs = parsed.d1_databases ?? [];
if (dbs.length === 0) {
  console.error("ERROR: wrangler.jsonc missing d1_databases configuration.");
  process.exit(1);
}
for (const db of dbs) {
  const id = typeof db.database_id === "string" ? db.database_id.trim() : "";
  if (!id || id === PLACEHOLDER_D1_DATABASE_ID || !UUID_RE.test(id)) {
    console.error(
      `ERROR: wrangler.jsonc D1 binding ${db.binding ?? "<unknown>"} uses placeholder or invalid ` +
        `database_id (${JSON.stringify(id)}); provision a real Cloudflare D1 UUID before deploy.`,
    );
    process.exit(1);
  }
}
console.log("wrangler.jsonc deploy config check passed.");
