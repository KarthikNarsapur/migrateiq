import { createHash } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import type { Plugin } from "vite";

const SOURCE = join(import.meta.dirname, "..", "collector", "migrateiq_collect.py");
/** Under assets/, because the deploy refuses anything else beside index.html (docs/web-hosting.md). */
const FILE = "assets/migrateiq_collect.py";

const sha256 = (bytes: Buffer): string => createHash("sha256").update(bytes).digest("hex");

/**
 * Serves the AWS collector script from our own site, with its SHA-256 for the page. The script's only
 * source is collector/ at the root of the repository. Without it there is no build.
 */
export function collectorScript(source = SOURCE): Plugin {
  if (!existsSync(source)) throw new Error(`The AWS collector script is missing: ${source}`);
  const script = readFileSync(source);
  const hash = sha256(script);
  return {
    name: "migrateiq-collector-script",
    config: () => ({
      define: {
        // Files under assets/ are cached for good, so the address changes with the content.
        __COLLECTOR_URL__: JSON.stringify(`/${FILE}?v=${hash.slice(0, 16)}`),
        __COLLECTOR_SHA256__: JSON.stringify(hash),
      },
    }),
    configureServer(server) {
      server.middlewares.use(`/${FILE}`, (_request, response) => void response.end(script));
    },
    generateBundle() {
      this.emitFile({ type: "asset", fileName: FILE, source: script });
    },
    writeBundle({ dir = "" }, bundle) {
      const shown = Object.values(bundle).some((file) => file.type === "chunk" && file.code.includes(hash));
      if (!shown || sha256(readFileSync(join(dir, FILE))) !== hash) {
        throw new Error("The published collector script does not match the checksum on the page.");
      }
    },
  };
}
