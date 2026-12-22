// @vitest-environment node
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, readdirSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterAll, beforeAll, expect, test } from "vitest";
import { build } from "vite";

const WEB = join(import.meta.dirname, "..");
let dist: string;

beforeAll(async () => {
  dist = mkdtempSync(join(tmpdir(), "nightshift-web-"));
  await build({
    root: WEB,
    logLevel: "error",
    build: { outDir: dist, emptyOutDir: true },
  });
}, 60_000);

afterAll(() => {
  rmSync(dist, { recursive: true });
});

function read(name: string): string {
  return readFileSync(join(dist, name), "utf8");
}

test("the built page has no inline script or style", () => {
  const html = read("index.html");
  const scripts = [...html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)];
  expect(scripts).toHaveLength(1);
  for (const [, attributes, content] of scripts) {
    expect(attributes).toMatch(/\bsrc="\/assets\/[^"]+\.js"/);
    expect(content).toBe("");
  }
  expect(html).toMatch(
    /<link rel="stylesheet"[^>]* href="\/assets\/[^"]+\.css"/,
  );
  expect(html).not.toMatch(/<style\b/i);
  expect(html).not.toMatch(/\sstyle\s*=/i);
  expect(html).not.toMatch(/\son[a-z]+\s*=/i);
  expect(html).not.toMatch(/javascript:|data:/i);
});

test("the page loads nothing from another site", () => {
  const files = readdirSync(join(dist, "assets"));
  const css = files.filter((name) => name.endsWith(".css"));
  expect(css).toHaveLength(1);
  for (const name of css) {
    expect(read(`assets/${name}`)).not.toMatch(/@import|url\(/i);
  }
  expect(files.filter((name) => !/\.(css|js)$/.test(name))).toEqual([]);
  expect(read("index.html")).not.toMatch(/(src|href)="(https?:)?\/\//i);
});

test("the security headers are exactly these", () => {
  const lines = read("_headers").trim().split("\n");
  expect(lines[0]).toBe("/*");
  const headers = new Map(
    lines.slice(1).map((line) => {
      const [name = "", ...value] = line.trim().split(": ");
      return [name, value.join(": ")];
    }),
  );
  expect(headers.get("Content-Security-Policy")?.split("; ")).toEqual([
    "default-src 'none'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self'",
    "connect-src 'self'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
  ]);
  headers.delete("Content-Security-Policy");
  expect(Object.fromEntries(headers)).toEqual({
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
  });
});

test("the generated API types are current", () => {
  const entry = createRequire(import.meta.url).resolve("openapi-typescript");
  const cli = join(dirname(entry), "..", "bin", "cli.js");
  const options = ["--immutable", "--output", "src/api-types.ts", "--check"];
  // Fails when the file differs. Run `make openapi` to fix it.
  execFileSync(process.execPath, [cli, "../api/openapi.json", ...options], {
    cwd: WEB,
    stdio: "pipe",
  });
});
