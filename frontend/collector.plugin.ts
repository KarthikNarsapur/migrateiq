import { createHash } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { basename, join } from "node:path";
import type { Plugin } from "vite";

const FOLDER = join(import.meta.dirname, "..", "collector");

const sha256 = (bytes: Buffer): string => createHash("sha256").update(bytes).digest("hex");

/**
 * Serves a collector script from our own site, with its SHA-256 for the page. The script's only
 * source is collector/ at the root of the repository. Without it there is no build. `name` is that of
 * the two constants of the page: __<name>_URL__ and __<name>_SHA256__.
 */
export function collectorScript(source = join(FOLDER, "migrateiq_collect.py"), name = "COLLECTOR"): Plugin {
  if (!existsSync(source)) throw new Error(`The collector script is missing: ${source}`);
  const script = readFileSync(source);
  const hash = sha256(script);
  /** Under assets/, because the deploy refuses anything else beside index.html (docs/web-hosting.md). */
  const file = `assets/${basename(source)}`;
  return {
    name: `migrateiq-script-${name.toLowerCase()}`,
    config: () => ({
      define: {
        // Files under assets/ are cached for good, so the address changes with the content.
        [`__${name}_URL__`]: JSON.stringify(`/${file}?v=${hash.slice(0, 16)}`),
        [`__${name}_SHA256__`]: JSON.stringify(hash),
      },
    }),
    configureServer(server) {
      server.middlewares.use(`/${file}`, (_request, response) => void response.end(script));
    },
    generateBundle() {
      this.emitFile({ type: "asset", fileName: file, source: script });
    },
    writeBundle({ dir = "" }, bundle) {
      const shown = Object.values(bundle).some((one) => one.type === "chunk" && one.code.includes(hash));
      if (!shown || sha256(readFileSync(join(dir, file))) !== hash) {
        throw new Error(`The published collector script does not match the checksum on the page: ${file}`);
      }
    },
  };
}

/** The scripts for AWS, for Azure and for Google Cloud. */
export const collectorScripts = (): Plugin[] => [
  collectorScript(),
  collectorScript(join(FOLDER, "migrateiq_collect_azure.py"), "AZURE_COLLECTOR"),
  collectorScript(join(FOLDER, "migrateiq_collect_gcp.py"), "GCP_COLLECTOR"),
];
