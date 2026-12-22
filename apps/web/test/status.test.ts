import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { loadStatus } from "../src/status";

const WORKING = {
  service: "nightshift-api",
  version: "0.0.0",
  commit: "abcdef0",
  database: "ok",
  schema_revision: "0001",
};

const request = vi.fn<typeof fetch>();

beforeEach(() => {
  request.mockReset();
  vi.stubGlobal("fetch", request);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function load() {
  return loadStatus(new AbortController().signal);
}

function answer(body: unknown, init?: ResponseInit): void {
  request.mockResolvedValue(new Response(JSON.stringify(body), init));
}

test("asks this site for the status and nothing else", async () => {
  answer(WORKING);
  await load();
  expect(request).toHaveBeenCalledTimes(1);
  expect(request.mock.calls[0]?.[0]).toBe("/api/v1/status");
  expect(request.mock.calls[0]?.[1]?.credentials).toBe("omit");
  expect(request.mock.calls[0]?.[1]?.redirect).toBe("error");
});

test("reports a working API", async () => {
  answer(WORKING);
  expect(await load()).toEqual({
    state: "working",
    version: "0.0.0",
    commit: "abcdef0",
    schemaRevision: "0001",
  });
});

test("reports an unavailable database", async () => {
  answer({ ...WORKING, database: "unavailable", schema_revision: null });
  expect(await load()).toEqual({
    state: "database_unavailable",
    version: "0.0.0",
    commit: "abcdef0",
  });
});

test.each([
  ["an extra field", { ...WORKING, extra: 1 }],
  ["a missing field", { service: "nightshift-api" }],
  ["another service", { ...WORKING, service: "other" }],
  ["an unknown database state", { ...WORKING, database: "maybe" }],
  ["a number as version", { ...WORKING, version: 1 }],
  ["a very long version", { ...WORKING, version: "1".repeat(101) }],
  [
    "a working database without a revision",
    { ...WORKING, schema_revision: null },
  ],
  ["no commit", { ...WORKING, commit: undefined }],
  ["a commit that is not hex", { ...WORKING, commit: "<b>abcdef0" }],
  ["a very long commit", { ...WORKING, commit: "a".repeat(41) }],
  ["a list", [WORKING]],
  ["null", null],
])("treats %s as unreachable", async (_name, body) => {
  answer(body);
  expect(await load()).toEqual({ state: "unreachable" });
});

test.each([401, 404, 500, 502, 503])(
  "treats status %i as unreachable, even with a valid body",
  async (status) => {
    answer(WORKING, { status });
    expect(await load()).toEqual({ state: "unreachable" });
  },
);

test("treats an answer that is not JSON as unreachable", async () => {
  request.mockResolvedValue(new Response("<!doctype html>"));
  expect(await load()).toEqual({ state: "unreachable" });
});

test("treats a network failure as unreachable", async () => {
  request.mockRejectedValue(new TypeError("Failed to fetch"));
  expect(await load()).toEqual({ state: "unreachable" });
});
