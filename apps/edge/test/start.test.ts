import { env } from "cloudflare:workers";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { handleApi } from "../src/proxy";
import { sign } from "../src/signature";

const SITE = "https://site.example.test";
const KEY = crypto.randomUUID();
const GOOD = {
  success: true,
  hostname: "site.example.test",
  action: "start_run",
};
const BODY = { incident_id: "inc_0001", turnstile_token: "the-token" };

const upstream = vi.fn<typeof fetch>();
const logged: string[] = [];
let challenge: () => Response;

/** The Worker always passes a string. */
function addressOf(url: Parameters<typeof fetch>[0]): string {
  return typeof url === "string" ? url : "";
}

beforeEach(() => {
  upstream.mockReset();
  challenge = () => Response.json(GOOD);
  upstream.mockImplementation((url) =>
    Promise.resolve(
      addressOf(url).startsWith("https://challenge.example.test/")
        ? challenge()
        : Response.json({ id: "run_1" }, { status: 202 }),
    ),
  );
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

function start(
  body: BodyInit = JSON.stringify(BODY),
  headers: Record<string, string> = {},
  settings: Env = env,
  country: string | undefined = "IN",
): Promise<Response> {
  const request = new Request(`${SITE}/api/v1/runs`, {
    cf: { country } as CfProperties,
    method: "POST",
    body,
    headers: {
      Origin: SITE,
      "Content-Type": "application/json",
      "Idempotency-Key": KEY,
      "CF-Connecting-IP": "198.51.100.7",
      ...headers,
    },
  });
  return handleApi(request, settings);
}

function calls(): { url: string; init: RequestInit }[] {
  return upstream.mock.calls.map(([url, init]) => ({
    url: addressOf(url),
    init: init ?? {},
  }));
}

async function expectRefusal(
  response: Response,
  status: number,
  code: string,
): Promise<void> {
  expect(response.status).toBe(status);
  expect(await response.json()).toMatchObject({ code });
  expect(calls().filter(({ url }) => url.includes("api.example.test"))).toEqual(
    [],
  );
}

test("checks the visitor, then sends a new and signed body", async () => {
  const response = await start();
  expect(response.status).toBe(202);
  const [check, api] = calls();
  expect(check?.url).toBe(
    "https://challenge.example.test/turnstile/v0/siteverify",
  );
  expect(JSON.parse(check?.init.body as string)).toEqual({
    secret: "test-turnstile-secret",
    response: "the-token",
    remoteip: "198.51.100.7",
  });
  expect(api?.url).toBe("https://api.example.test/api/v1/runs");
  const sent = api?.init.body as Uint8Array<ArrayBuffer>;
  const text = new TextDecoder().decode(sent);
  expect(JSON.parse(text)).toEqual({
    incident_id: "inc_0001",
    idempotency_key: KEY,
    visitor_address: "198.51.100.7",
    // echo -n the-token | sha256sum
    challenge_sha256: await hash("the-token"),
  });
  expect(text).not.toContain("the-token");
  const headers = new Headers(api?.init.headers);
  expect(headers.get("X-Edge-Signature")).toBe(
    await sign("ab".repeat(32), {
      timestamp: Number(headers.get("X-Edge-Timestamp")),
      method: "POST",
      target: "/api/v1/runs",
      body: sent,
    }),
  );
});

async function hash(text: string): Promise<string> {
  const bytes = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(text),
  );
  return [...new Uint8Array(bytes)]
    .map((byte) => byte.toString(16).padStart(2, "0"))
    .join("");
}

test.each([
  { success: false },
  { ...GOOD, success: "true" },
  { ...GOOD, hostname: "evil.example.test" },
  { ...GOOD, action: "sign_in" },
  { success: true },
  null,
  [],
])("refuses a visitor whose check says %o", async (answer) => {
  challenge = () => Response.json(answer);
  await expectRefusal(await start(), 403, "challenge_failed");
});

test.each([
  () => new Response("<h1>down</h1>", { status: 500 }),
  () => new Response(null, { status: 302, headers: { Location: SITE } }),
  () => {
    throw new Error("connect refused");
  },
])("lets nobody in while the check is down", async (answer) => {
  challenge = answer;
  await expectRefusal(await start(), 502, "bad_gateway");
  expect(logged.join()).toContain("challenge_unavailable");
});

test.each([
  { Origin: "https://evil.example.test" },
  { Origin: "null" },
  { Origin: "" },
])("refuses a start from another site: %o", async (headers) => {
  await expectRefusal(await start(undefined, headers), 403, "forbidden");
  expect(upstream).not.toHaveBeenCalled();
});

test.each([
  ["no JSON", "x", {}],
  ["an empty body", "", {}],
  ["a list", "[]", {}],
  ["null", "null", {}],
  ["free text", JSON.stringify({ ...BODY, prompt: "hello" }), {}],
  ["another ID", JSON.stringify({ ...BODY, incident_id: "../x" }), {}],
  ["no token", JSON.stringify({ incident_id: "inc_0001" }), {}],
  ["an empty token", JSON.stringify({ ...BODY, turnstile_token: "" }), {}],
  [
    "a long token",
    JSON.stringify({ ...BODY, turnstile_token: "x".repeat(2049) }),
    {},
  ],
  ["a long body", JSON.stringify(BODY) + " ".repeat(5000), {}],
  ["no key", JSON.stringify(BODY), { "Idempotency-Key": "" }],
  ["a form", JSON.stringify(BODY), { "Content-Type": "text/plain" }],
])("refuses %s before asking anyone", async (_name, body, headers) => {
  const response = await start(body, headers);
  await expectRefusal(response, 422, "invalid_request");
  expect(upstream).not.toHaveBeenCalled();
});

test("needs the visitor's address from Cloudflare", async () => {
  const request = new Request(`${SITE}/api/v1/runs`, {
    cf: { country: "IN" } as CfProperties,
    method: "POST",
    body: JSON.stringify(BODY),
    headers: {
      Origin: SITE,
      "Content-Type": "application/json",
      "Idempotency-Key": KEY,
    },
  });
  await expectRefusal(await handleApi(request, env), 502, "bad_gateway");
  expect(logged.join()).toContain("no_visitor_address");
});

test.each([
  { TURNSTILE_SECRET_KEY: "" },
  { TURNSTILE_ORIGIN: "http://challenge.example.test" },
])("needs safe settings: %o", async (change) => {
  const response = await start(undefined, {}, { ...env, ...change });
  await expectRefusal(response, 502, "bad_gateway");
  expect(upstream).not.toHaveBeenCalled();
});

test("never logs the token or the address", async () => {
  upstream.mockRejectedValue(new Error("the-token 198.51.100.7"));
  await start();
  expect(logged).toHaveLength(1);
  expect(logged.join()).not.toMatch(/the-token|198\.51\.100\.7/);
});

test.each(["DE", "FR", "GP", "IS", "NO", "CH", "GB", "T1", "XX", ""])(
  "starts nothing from %s on the free tier",
  async (country) => {
    const response = await start(undefined, {}, env, country);
    await expectRefusal(response, 403, "region_unavailable");
    expect(upstream).not.toHaveBeenCalled();
  },
);

test("a paid key works everywhere", async () => {
  const paid = { ...env, LLM_FREE_TIER: "no" };
  expect((await start(undefined, {}, paid, "DE")).status).toBe(202);
});
