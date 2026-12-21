// @vitest-environment node
/**
 * Acceptance (T1-5): the CSP is asserted against the built index.html.
 *
 * 1. The Content-Security-Policy that CloudFront and Cloudflare Pages send is defined once, in
 *    infra/modules/web/security_headers.json. It is read here and must stay strict: no
 *    'unsafe-inline' or 'unsafe-eval', scripts and styles from 'self' only, and connect-src
 *    built from the API, upload and Cognito origins the app calls.
 * 2. A real production build is run into a temporary directory, and its index.html and every
 *    emitted file are checked against that policy: no inline script, no inline style, no
 *    inline event handler, nothing loaded from another origin.
 */
import { mkdtempSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { build } from "vite";

const FRONTEND = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const INFRA = resolve(FRONTEND, "..", "infra");

function stripComments(code: string): string {
  return code
    .split("\n")
    .filter((line) => !line.trimStart().startsWith("#") && !line.trimStart().startsWith("//"))
    .join("\n");
}

/**
 * The CSP directives as defined once for every web host: infra/modules/web/security_headers.json.
 * CloudFront (the response headers policy) and Cloudflare Pages (scripts/render_pages_headers.py)
 * both read it.
 */
function webModuleCsp(): { directives: Map<string, string>; code: string } {
  const shared = JSON.parse(readFileSync(join(INFRA, "modules", "web", "security_headers.json"), "utf8")) as {
    content_security_policy: string[];
  };
  const directives = new Map<string, string>();
  for (const entry of shared.content_security_policy) {
    const space = entry.indexOf(" ");
    directives.set(entry.slice(0, space), entry.slice(space + 1));
  }
  const code = stripComments(readFileSync(join(INFRA, "modules", "web", "cloudfront.tf"), "utf8"));
  return { directives, code };
}

describe("CSP in infra/modules/web", () => {
  const { directives, code } = webModuleCsp();

  it("never allows unsafe-inline, unsafe-eval, wildcards or data: for scripts", () => {
    for (const [name, value] of directives) {
      expect(value, name).not.toMatch(/'unsafe-inline'|'unsafe-eval'|'unsafe-hashes'|'wasm-unsafe-eval'/);
      expect(value, name).not.toMatch(/(^|\s)(\*|https:|http:)(\s|$)/);
    }
    expect(directives.get("script-src")).toBe("'self'");
    expect(directives.get("style-src")).toBe("'self'");
    expect(directives.get("default-src")).toBe("'self'");
    expect(directives.get("object-src")).toBe("'none'");
    expect(directives.get("frame-ancestors")).toBe("'none'");
    expect(directives.get("base-uri")).toBe("'self'");
    expect(directives.get("form-action")).toBe("'self'");
  });

  it("builds connect-src from 'self' and the API, upload and Cognito origins", () => {
    expect(directives.get("connect-src")).toBe("{connect_src}");
    expect(code).toContain('jsondecode(file("${path.module}/security_headers.json"))');
    expect(code).toContain('"{connect_src}", local.csp_connect_src)');
    const connect = /csp_connect_src\s*=\s*join\(" ", compact\(\[([^\]]*)\]\)\)/.exec(code);
    expect(connect, "csp_connect_src local").not.toBeNull();
    const parts = (connect?.[1] ?? "").split(",").map((p) => p.trim());
    expect(parts).toEqual(
      expect.arrayContaining(["\"'self'\"", "var.api_origin", "var.upload_origin", "var.cognito_origin"]),
    );
    expect(parts).toHaveLength(4);
  });

  it("is wired in the dev stack with the API, upload and Cognito origins", () => {
    const dev = stripComments(readFileSync(join(INFRA, "envs", "dev", "main.tf"), "utf8"));
    const web = dev.slice(dev.indexOf('module "web"'));
    const block = web.slice(0, web.indexOf("\n}\n"));
    expect(block).toMatch(/api_origin\s*=\s*local\.api_origin/);
    expect(block).toMatch(/upload_origin\s*=\s*local\.upload_origin/);
    expect(block).toMatch(/cognito_origin\s*=\s*local\.cognito_origin/);
    // The same origins the app is configured with (src/config.ts).
    expect(dev).toMatch(/upload_origin\s*=\s*"https:\/\/\$\{module\.storage\.upload_bucket_name\}\.s3\.\$\{var\.aws_region\}\.amazonaws\.com"/);
    expect(dev).toMatch(/cognito_origin\s*=.*"https:\/\/\$\{local\.cognito_domain_prefix\}\.auth\.\$\{var\.aws_region\}\.amazoncognito\.com"/);
    // The managed login domain prefix is derived from a hash of the account ID, never written out.
    expect(dev).toMatch(/substr\(sha256\(data\.aws_caller_identity\.current\.account_id\), 0, 8\)/);
    expect(dev).toMatch(/domain_prefix\s*=\s*local\.cognito_domain_prefix/);
    expect(dev).toMatch(/"\$\{local\.web_app_origin\}\/auth\/callback"/);
  });
});

describe("built index.html against the CSP", () => {
  let outDir = "";
  let html = "";
  let files: string[] = [];

  beforeAll(async () => {
    outDir = mkdtempSync(join(tmpdir(), "migrateiq-csp-"));
    await build({
      root: FRONTEND,
      configFile: join(FRONTEND, "vite.config.ts"),
      logLevel: "silent",
      mode: "production",
      build: { outDir, emptyOutDir: true },
    });
    html = readFileSync(join(outDir, "index.html"), "utf8");
    const walk = (dir: string): string[] =>
      readdirSync(dir, { withFileTypes: true }).flatMap((entry) =>
        entry.isDirectory() ? walk(join(dir, entry.name)) : [relative(outDir, join(dir, entry.name))],
      );
    files = walk(outDir);
  });

  afterAll(() => {
    if (outDir) rmSync(outDir, { recursive: true, force: true });
  });

  it("emits static files only: index.html and hashed assets", () => {
    expect(files).toContain("index.html");
    for (const file of files) {
      // Fonts are the self-hosted Roboto files (@fontsource/roboto), served from 'self'.
      expect(file).toMatch(/^(index\.html|assets\/[A-Za-z0-9_-]+\.(js|css|woff2|woff))$/);
    }
    expect(files.some((f) => f.endsWith(".map"))).toBe(false);
  });

  it("has no inline script: every script element has a same-origin src", () => {
    const scripts = [...html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)];
    expect(scripts.length).toBeGreaterThan(0);
    for (const [, attributes = "", body = ""] of scripts) {
      expect(body.trim(), "inline script body").toBe("");
      const src = /\ssrc="([^"]+)"/.exec(attributes)?.[1];
      expect(src, "script without src").toBeDefined();
      expect(src).toMatch(/^\/assets\/[A-Za-z0-9_-]+\.js$/);
    }
  });

  it("has no inline style and no inline event handler", () => {
    expect(html).not.toMatch(/<style\b/i);
    expect(html).not.toMatch(/\sstyle\s*=/i);
    expect(html).not.toMatch(/\son[a-z]+\s*=/i);
    expect(html).not.toMatch(/javascript:/i);
  });

  it("sends no Referer, matching the CloudFront Referrer-Policy", () => {
    expect(html).toMatch(/<meta name="referrer" content="no-referrer"/);
    const policy = readFileSync(join(INFRA, "modules", "web", "cloudfront.tf"), "utf8");
    expect(policy).toMatch(/referrer_policy\s*=\s*"no-referrer"/);
  });

  it("loads nothing from another origin", () => {
    for (const [, url = ""] of html.matchAll(/\s(?:src|href)="([^"]*)"/gi)) {
      expect(url, url).toMatch(/^\/(?!\/)/);
    }
    expect(html).not.toMatch(/(https?:)?\/\/[a-z0-9.-]+\.[a-z]{2,}/i);
    for (const file of files.filter((f) => f.endsWith(".css"))) {
      const css = readFileSync(join(outDir, file), "utf8");
      expect(css, file).not.toMatch(/@import|url\(\s*["']?(https?:)?\/\//i);
    }
  });

  it("serves the self-hosted fonts as same-origin files, never as data: URIs", () => {
    const css = files.filter((f) => f.endsWith(".css")).map((f) => readFileSync(join(outDir, f), "utf8"));
    const faces = css.flatMap((c) => [...c.matchAll(/@font-face\s*\{[^}]*\}/g)].map((m) => m[0]));
    expect(faces.length).toBeGreaterThan(0);
    for (const face of faces) {
      const urls = [...face.matchAll(/url\(\s*["']?([^"')]+)/g)].map((m) => m[1] ?? "");
      expect(urls.length, face).toBeGreaterThan(0);
      for (const url of urls) {
        expect(url).toMatch(/^\/assets\/[A-Za-z0-9_-]+\.woff2?$/);
      }
    }
    for (const c of css) expect(c).not.toMatch(/url\(\s*["']?data:/i);
  });

  it("ships no eval or string-compiled code in the bundle", () => {
    for (const file of files.filter((f) => f.endsWith(".js"))) {
      const js = readFileSync(join(outDir, file), "utf8");
      expect(js, file).not.toMatch(/\beval\(|new Function\(/);
    }
  });
});
