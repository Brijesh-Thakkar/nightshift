import { env, exports } from "cloudflare:workers";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { MAX_RESPONSE_BYTES, TIMEOUT_MS, handleApi } from "../src/proxy";
import { sign } from "../src/signature";

const SITE = "https://site.example.test";
const STATUS = `${SITE}/api/v1/status`;
const REQUEST_ID = "0123456789abcdef0123456789abcdef";

const upstream = vi.fn<typeof fetch>();
const logged: string[] = [];

/** The Response must be made during the call: the runtime ties it to a request. */
function answerWith(make: () => Response): void {
  upstream.mockImplementation(() => Promise.resolve(make()));
}

beforeEach(() => {
  upstream.mockReset();
  answerWith(apiAnswer);
  vi.stubGlobal("fetch", upstream);
  logged.length = 0;
  vi.spyOn(console, "error").mockImplementation((line: string) => {
    logged.push(line);
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function apiAnswer(
  body: BodyInit = '{"service":"nightshift-api"}',
  init: ResponseInit = {},
): Response {
  return new Response(body, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      "X-Request-ID": REQUEST_ID,
      ...(init.headers as Record<string, string> | undefined),
    },
  });
}

/** Expect a 502 for this reason, which only the log may show. */
async function expectFailure(
  response: Response,
  reason: string,
): Promise<void> {
  await expectError(response, 502, "bad_gateway");
  expect(
    logged.map((line) => (JSON.parse(line) as { reason: string }).reason),
  ).toEqual([reason]);
}

/** Read what the Worker sent to the API. */
function sent(): { url: string; init: RequestInit; headers: Headers } {
  expect(upstream).toHaveBeenCalledTimes(1);
  const [url, init] = upstream.mock.calls[0] ?? [];
  if (typeof url !== "string" || init === undefined) {
    throw new Error("expected fetch(url, init)");
  }
  return { url, init, headers: new Headers(init.headers) };
}

async function expectError(
  response: Response,
  status: number,
  code: string,
): Promise<void> {
  expect(response.status).toBe(status);
  const text = await response.text();
  const body = JSON.parse(text) as Record<string, unknown>;
  expect(Object.keys(body).sort()).toEqual(["code", "message", "request_id"]);
  expect(body["code"]).toBe(code);
  expect(body["request_id"]).toMatch(/^[0-9a-f]{32}$/);
  expect(response.headers.get("X-Request-ID")).toBe(body["request_id"]);
  expect(text).not.toContain("api.example.test");
}

test("forwards the status request and signs it", async () => {
  const before = Math.floor(Date.now() / 1000);
  const response = await exports.default.fetch(STATUS);

  expect(response.status).toBe(200);
  expect(await response.json()).toEqual({ service: "nightshift-api" });
  const { url, init, headers } = sent();
  expect(url).toBe("https://api.example.test/api/v1/status");
  expect(init.method).toBe("GET");
  expect(init.redirect).toBe("manual");
  expect(init.signal).toBeInstanceOf(AbortSignal);
  const timestamp = Number(headers.get("X-Edge-Timestamp"));
  expect(timestamp).toBeGreaterThanOrEqual(before);
  expect(timestamp).toBeLessThanOrEqual(Math.floor(Date.now() / 1000));
  expect(headers.get("X-Edge-Signature")).toBe(
    await sign("ab".repeat(32), {
      timestamp,
      method: "GET",
      target: "/api/v1/status",
      body: new Uint8Array(),
    }),
  );
});

test.each([
  "/api/v1/incidents",
  "/api/v1/benchmarks",
  `/api/v1/runs/run_${"0".repeat(32)}`,
  `/api/v1/runs/run_${"0".repeat(32)}/events`,
  `/api/v1/runs/run_${"0".repeat(32)}/events?after=12`,
])("forwards %s", async (target) => {
  const response = await handleApi(new Request(SITE + target), env);
  expect(response.status).toBe(200);
  expect(sent().url).toBe(`https://api.example.test${target}`);
});

test("sends no header that came from the client", async () => {
  await exports.default.fetch(STATUS, {
    headers: {
      Authorization: "Bearer secret",
      Cookie: "session=secret",
      "X-Edge-Signature": "0".repeat(64),
      "X-Edge-Timestamp": "1",
      "X-Forwarded-Host": "evil.example.test",
      "X-Request-ID": "chosen-by-client",
    },
  });
  const { headers } = sent();
  expect([...headers.keys()].sort()).toEqual([
    "x-edge-signature",
    "x-edge-timestamp",
  ]);
  expect(headers.get("X-Edge-Timestamp")).not.toBe("1");
  expect(headers.get("X-Edge-Signature")).not.toBe("0".repeat(64));
});

test.each([
  ["GET", "/api"],
  ["GET", "/api/"],
  ["GET", "/api/v1"],
  ["GET", "/api/v1/status/"],
  ["GET", "/api/v1/status?x=1"],
  ["GET", "/api/v1/%73tatus"],
  ["GET", "/api/v1/status%2F..%2F..%2Freadyz"],
  ["GET", "/api/v1/../../readyz"],
  ["GET", "/api//v1/status"],
  ["GET", "/api/v1/runs"],
  ["GET", "/healthz"],
  ["GET", "/readyz"],
  ["HEAD", "/api/v1/status"],
  ["OPTIONS", "/api/v1/status"],
  ["POST", "/api/v1/status"],
  ["GET", "/api/v1/incidents?x=1"],
  ["GET", "/api/v1/runs/run_1"],
  ["GET", `/api/v1/runs/run_${"0".repeat(32)}?x=1`],
  ["GET", `/api/v1/runs/run_${"0".repeat(32)}/events?after=x`],
  ["GET", `/api/v1/runs/run_${"0".repeat(32)}/events?after=1&after=2`],
  ["GET", `/api/v1/runs/run_${"0".repeat(32)}/other`],
  ["POST", `/api/v1/runs/run_${"0".repeat(32)}`],
  ["POST", "/api/v1/runs/"],
  ["POST", "/api/v1/runs?x=1"],
  ["PUT", "/api/v1/runs"],
  ["POST", "/internal/tasks/run"],
  ["DELETE", "/api/v1/status"],
])("answers %s %s with 404 and never calls the API", async (method, target) => {
  const response = await handleApi(
    new Request(`${SITE}${target}`, { method }),
    env,
  );
  await expectError(response, 404, "not_found");
  expect(upstream).not.toHaveBeenCalled();
});

test("the API address never depends on the request", async () => {
  await handleApi(
    new Request("https://evil.example.test/api/v1/status", {
      headers: { Host: "evil.example.test" },
    }),
    env,
  );
  expect(sent().url).toBe("https://api.example.test/api/v1/status");
});

test("returns only the status, content type and request ID", async () => {
  answerWith(() =>
    apiAnswer('{"code":"unavailable"}', {
      status: 503,
      headers: {
        "Set-Cookie": "a=b",
        Server: "internal-server",
        Via: "internal-proxy",
        "Access-Control-Allow-Origin": "*",
        "X-Internal": "yes",
      },
    }),
  );
  const response = await exports.default.fetch(STATUS);
  expect(response.status).toBe(503);
  expect(Object.fromEntries(response.headers)).toEqual({
    "cache-control": "no-store",
    "content-security-policy": "default-src 'none'; frame-ancestors 'none'",
    "content-type": "application/json",
    "cross-origin-resource-policy": "same-origin",
    "permissions-policy": "camera=(), geolocation=(), microphone=()",
    "referrer-policy": "no-referrer",
    "strict-transport-security": "max-age=31536000; includeSubDomains",
    "x-content-type-options": "nosniff",
    "x-request-id": REQUEST_ID,
  });
});

test("errors made by the Worker have the security headers too", async () => {
  const response = await exports.default.fetch(`${SITE}/api/nothing`);
  await expectError(response, 404, "not_found");
  expect(response.headers.get("X-Content-Type-Options")).toBe("nosniff");
  expect(response.headers.get("Content-Security-Policy")).toContain(
    "default-src 'none'",
  );
  expect(response.headers.get("Strict-Transport-Security")).not.toBeNull();
});

test("replaces a malformed request ID", async () => {
  answerWith(() =>
    apiAnswer("{}", { headers: { "X-Request-ID": "<script>" } }),
  );
  const response = await exports.default.fetch(STATUS);
  expect(response.status).toBe(200);
  expect(response.headers.get("X-Request-ID")).toMatch(/^[0-9a-f]{32}$/);
});

test.each([301, 302, 303, 307, 308])(
  "turns a %i redirect into a 502 without following it",
  async (status) => {
    answerWith(
      () =>
        new Response(null, {
          status,
          headers: { Location: "https://api.example.test/elsewhere" },
        }),
    );
    await expectFailure(await exports.default.fetch(STATUS), "redirect");
    expect(upstream).toHaveBeenCalledTimes(1);
  },
);

test("turns a network failure into a 502", async () => {
  upstream.mockRejectedValue(new Error("connect api.example.test refused"));
  await expectFailure(await exports.default.fetch(STATUS), "network_error");
});

test("turns an HTML error page into a 502", async () => {
  answerWith(
    () =>
      new Response("<h1>api.example.test is down</h1>", {
        status: 503,
        headers: { "Content-Type": "text/html" },
      }),
  );
  await expectFailure(await exports.default.fetch(STATUS), "not_json");
});

test("hides that the API refused the signature", async () => {
  answerWith(() => apiAnswer("{}", { status: 401 }));
  await expectFailure(await exports.default.fetch(STATUS), "signature_refused");
});

test("accepts an answer at the size limit and refuses a larger one", async () => {
  answerWith(() => apiAnswer("x".repeat(MAX_RESPONSE_BYTES)));
  const response = await exports.default.fetch(STATUS);
  expect((await response.text()).length).toBe(MAX_RESPONSE_BYTES);

  answerWith(() => apiAnswer("x".repeat(MAX_RESPONSE_BYTES + 1)));
  await expectFailure(await exports.default.fetch(STATUS), "too_large");
});

test("waits 8 seconds and no longer", () => {
  expect(TIMEOUT_MS).toBe(8000);
});

test("gives up on an API that never answers", async () => {
  upstream.mockImplementation(
    (_url, init) =>
      new Promise((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => {
          reject(new Error("aborted"));
        });
      }),
  );
  await expectFailure(await handleApi(new Request(STATUS), env, 50), "timeout");
});

test("gives up on an answer that stops halfway", async () => {
  const stalled = () =>
    new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode("{"));
      },
    });
  answerWith(() => apiAnswer(stalled()));
  await expectFailure(await handleApi(new Request(STATUS), env, 50), "timeout");
});

test.each([
  { API_ORIGIN: undefined },
  { API_ORIGIN: "" },
  { API_ORIGIN: "http://api.example.test" },
  { API_ORIGIN: "https://api.example.test/path" },
  { API_ORIGIN: "https://user:pass@api.example.test" },
  { API_ORIGIN: "not a url" },
  { API_ORIGIN: "https://api.example.test/" },
  { EDGE_HMAC_KEY: "" },
  { EDGE_HMAC_KEY: "short" },
])("never calls the API with unsafe settings: %o", async (change) => {
  // The types say that every setting exists. A wrong deploy can still miss one.
  const settings = { ...env, ...change } as Env;
  const response = await handleApi(new Request(STATUS), settings);
  await expectFailure(response, "bad_settings");
  expect(upstream).not.toHaveBeenCalled();
});

test("runs these tests without the address of the production API", () => {
  expect(env.API_ORIGIN).toBe("https://api.example.test");
});

test("allows plain HTTP only to this machine", async () => {
  const local = { ...env, API_ORIGIN: "http://127.0.0.1:8000" };
  expect((await handleApi(new Request(STATUS), local)).status).toBe(200);
});

test("logs why it failed, without the address or the key", async () => {
  upstream.mockRejectedValue(new Error("connect api.example.test refused"));
  const response = await exports.default.fetch(STATUS);
  const requestId = response.headers.get("X-Request-ID");
  expect(logged).toEqual([
    JSON.stringify({
      event: "api call failed",
      reason: "network_error",
      request_id: requestId,
    }),
  ]);
});
