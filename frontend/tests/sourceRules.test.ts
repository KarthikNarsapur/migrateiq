// @vitest-environment node
/** Static guards on the source, alongside the ESLint rules (eslint.config.js). */
import { readFileSync, readdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const SRC = join(ROOT, "src");

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) =>
    e.isDirectory() ? sources(join(dir, e.name)) : /\.(ts|tsx)$/.test(e.name) ? [join(dir, e.name)] : [],
  );
}

describe("source rules", () => {
  // Comments may name what is forbidden; only code is checked.
  const files = sources(SRC).map((path) => ({
    path,
    code: readFileSync(path, "utf8")
      .replace(/\/\*[\s\S]*?\*\//g, "")
      .replace(/^\s*\/\/.*$/gm, ""),
  }));

  it("never touches localStorage, cookies or IndexedDB", () => {
    for (const { path, code } of files) {
      expect(code, path).not.toMatch(/localStorage|document\.cookie|indexedDB/);
    }
  });

  it("uses sessionStorage only in the OAuth redirect module", () => {
    for (const { path, code } of files) {
      if (path.endsWith(join("auth", "oauth.ts"))) continue;
      expect(code, path).not.toMatch(/sessionStorage/);
    }
  });

  it("never renders HTML from data or uses inline styles", () => {
    for (const { path, code } of files) {
      expect(code, path).not.toMatch(/dangerouslySetInnerHTML|innerHTML|outerHTML|insertAdjacentHTML/);
      expect(code, path).not.toMatch(/\sstyle=\{/);
      expect(code, path).not.toMatch(/\beval\(|new Function\(/);
    }
  });

  it("never sends a tenant or user id to the API", () => {
    for (const { path, code } of files) {
      expect(code, path).not.toMatch(/tenant_id|custom:tenant_id|user_id|cognito:username/);
    }
  });

  it("pins every dependency to an exact version", () => {
    const pkg = JSON.parse(readFileSync(join(ROOT, "package.json"), "utf8")) as Record<string, Record<string, string>>;
    for (const group of ["dependencies", "devDependencies"]) {
      for (const [name, version] of Object.entries(pkg[group] ?? {})) {
        expect(version, name).toMatch(/^\d+\.\d+\.\d+$/);
      }
    }
  });

  it("documents placeholders only in .env.example", () => {
    const example = readFileSync(join(ROOT, ".env.example"), "utf8");
    expect(example).not.toMatch(/\b\d{12}\b/); // no account IDs
    for (const line of example.split("\n").filter((l) => /^VITE_/.test(l))) {
      expect(line).toMatch(/example|EXAMPLE|abc123|ap-south-1$/);
    }
  });
});
