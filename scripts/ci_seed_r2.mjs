// Local regression-fixture R2 import only. Never calls Wrangler's remote API.
// This uses the same Miniflare v4 compatibility entrypoint and v3 storage
// layout as the lockfile's Wrangler `r2 object put --local` implementation.
import { createHash } from "node:crypto";
import { readFile, readdir } from "node:fs/promises";
import { basename, join } from "node:path";
import { performance } from "node:perf_hooks";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";
import { unstable_readConfig } from "wrangler";

const [, , fixture, mode, ...extra] = process.argv;
const pilotOnly = fixture === "pilot" && mode === "--pilot-only";
if (extra.length || !["pilot", "seed"].includes(fixture) || (mode !== undefined && !pilotOnly)) {
  throw new Error("usage: ci_seed_r2.mjs {pilot|seed} [--pilot-only] (disposable workspace only)");
}
if ((await readFile(".lexgraph-ci-fixture", "utf8")).trim() !== fixture) {
  throw new Error("Disposable fixture workspace marker mismatch");
}
const start = performance.now();
const sha256 = (bytes) => createHash("sha256").update(bytes).digest("hex");
const objects = new Map();
let pilotKeys;
if (pilotOnly) {
  const corpus = JSON.parse(await readFile("build/pilot/corpus.json", "utf8"));
  const release = corpus.releases.REL_PILOT_1;
  pilotKeys = new Set([release.manifest.r2_key, ...release.nodes.map((node) => node.r2_key)]);
}
for (const kind of fixture === "pilot" ? ["pilot"] : ["pilot", "seed"]) {
  const tree = `build/${kind}/r2`;
  for (const entry of await readdir(tree, { recursive: true, withFileTypes: true })) {
    if (entry.isDirectory()) continue;
    if (!entry.isFile()) throw new Error(`Not a regular fixture object: ${entry.name}`);
    const path = join(entry.parentPath, entry.name);
    const key = path.slice(tree.length + 1);
    if (pilotKeys && !pilotKeys.has(key)) continue;
    const body = await readFile(path);
    const digest = sha256(body);
    if (basename(key) !== `${digest}.json` || body.length >= 2_000_000) {
      throw new Error(`Invalid content-addressed fixture object: ${key}`);
    }
    if (objects.has(key) && !objects.get(key).body.equals(body)) throw new Error(`Conflicting object: ${key}`);
    objects.set(key, { body, digest });
  }
}
if (objects.size === 0 || (pilotKeys && objects.size !== pilotKeys.size)) {
  throw new Error("Missing R2 regression fixture objects");
}

const config = unstable_readConfig({ config: "wrangler.jsonc" });
const binding = config.r2_buckets.find((bucket) => bucket.binding === "CONTENT_BUCKET");
if (!binding || binding.remote) throw new Error("Expected a local CONTENT_BUCKET binding");
const buckets = [...new Set([binding.bucket_name, binding.preview_bucket_name].filter(Boolean))];
const cacheControl = "public, max-age=31536000, immutable";
const contentType = "application/json";
const mf = new Miniflare(convertV4MiniflareOptions({
  modules: true,
  script: "export default { fetch: () => new Response(null, {status: 404}) };",
  host: "127.0.0.1",
  port: 0,
  resourcePersistencePath: ".wrangler/state/v3",
  r2Buckets: Object.fromEntries(buckets.map((name, i) => [`FIXTURE_${i}`, name])),
}));
try {
  for (const [i, name] of buckets.entries()) {
    const bucket = await mf.getR2Bucket(`FIXTURE_${i}`);
    for (const [key, { body, digest }] of objects) {
      const existing = await bucket.head(key);
      if (!existing) {
        await bucket.put(key, body, { sha256: digest, httpMetadata: { cacheControl, contentType } });
      }
      const stored = await bucket.get(key);
      if (!stored || stored.size !== body.length || stored.httpMetadata?.contentType !== contentType ||
          stored.httpMetadata.cacheControl !== cacheControl || sha256(Buffer.from(await stored.arrayBuffer())) !== digest) {
        throw new Error(`Stored local fixture does not match: ${name}/${key}`);
      }
    }
  }
  console.log(`R2 loaded and hash-checked: ${objects.size} objects × ${buckets.length} buckets (${((performance.now() - start) / 1000).toFixed(2)} s)`);
} finally {
  await mf.dispose();
}
