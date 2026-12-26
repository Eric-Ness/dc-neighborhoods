// Loaded before every JavaScript test (node --import). Lets plain Node import the site's and Workers' source as it is:
// TypeScript files named without an extension, JSON without import attributes, and the two things only Astro and
// Cloudflare provide. Real network requests fail the test.
import { registerHooks } from "node:module";
import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const EMAIL = "data:text/javascript,export class EmailMessage { constructor(from, to, raw) { Object.assign(this, { from, to, raw }); } }";

registerHooks({
  resolve(specifier, context, next) {
    if (specifier === "cloudflare:email") return { url: EMAIL, format: "module", shortCircuit: true };
    if (/^\.{1,2}\//.test(specifier) && !/\.\w+$/.test(specifier)) {
      const url = new URL(`${specifier}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(url))) return { url: url.href, shortCircuit: true };
    }
    if (specifier.endsWith(".json")) return { url: new URL(specifier, context.parentURL).href, format: "module", shortCircuit: true };
    return next(specifier, context);
  },
  load(url, context, next) {
    if (url.endsWith("/crime/src/data/crime.json")) return { format: "module", source: `export default ${JSON.stringify(CRIME)}`, shortCircuit: true };
    if (url.startsWith("file:") && url.endsWith(".json")) {
      return { format: "module", source: `export default ${readFileSync(fileURLToPath(url), "utf8")}`, shortCircuit: true };
    }
    if (url.endsWith("/site/src/lib/data.ts")) {
      // Astro's bundler turns import.meta.glob into the data files; the tests supply their own (see hoods.mjs).
      const source = readFileSync(fileURLToPath(url), "utf8").replace(/import\.meta\.glob<[^;]*;/, "(globalThis as any).__HOODS__;");
      return { format: "module-typescript", source, shortCircuit: true };
    }
    return next(url, context);
  },
});

globalThis.fetch = async (url) => { throw new Error(`a test tried to use the network: ${url}`); };

const months = Array.from({ length: 24 }, (_, i) => `${2024 + Math.floor((i + 11) / 12)}-${String(((i + 11) % 12) + 1).padStart(2, "0")}`);
const CRIME = {
  generated_at: "2026-12-21T12:00:00Z", source: "DC", months, violent: ["HOMICIDE", "ROBBERY"],
  dc: { offenses: {} }, wards: [], unknown_ward: {}, areas: [],
};
