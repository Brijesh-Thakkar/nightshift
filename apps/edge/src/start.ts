// A visitor starts a run. The browser sends an incident ID, a Turnstile token and an
// Idempotency-Key header, and nothing else (SEC-12). The token is checked here, so its
// secret stays with Cloudflare, and the API gets only a hash of it. The API uses that
// hash to accept each token once, because Turnstile notices a second use too late.

import { UpstreamError } from "./proxy";
import { mayStart } from "./region";
import { checkChallenge } from "./turnstile";

const MAX_BODY_BYTES = 4096;
const MAX_TOKEN_CHARS = 2048;
const INCIDENT_ID = /^inc_[a-z0-9]{4,32}$/;
const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

/** What the API takes. apps/api/src/nightshift_api/views.py has the same names. */
export interface Start {
  incident_id: string;
  idempotency_key: string;
  visitor_address: string;
  challenge_sha256: string;
}

type Refusal =
  "invalid_request" | "forbidden" | "challenge_failed" | "region_unavailable";

export async function readStart(
  request: Request,
  env: Env,
  timeoutMs: number,
): Promise<Start | Refusal> {
  const site = new URL(request.url);
  // Another site could make a visitor's browser use up their runs.
  if (request.headers.get("Origin") !== site.origin) {
    return "forbidden";
  }
  if (!mayStart(request.cf?.country, env.LLM_FREE_TIER)) {
    return "region_unavailable";
  }
  const key = (request.headers.get("Idempotency-Key") ?? "").toLowerCase();
  const type = request.headers.get("Content-Type") ?? "";
  if (!UUID.test(key) || !/^application\/json(;|$)/i.test(type)) {
    return "invalid_request";
  }
  const body = parse(await readLimited(request));
  if (body === undefined) {
    return "invalid_request";
  }
  // Cloudflare sets this header itself and removes one that a client sent.
  const address = request.headers.get("CF-Connecting-IP");
  if (address === null) {
    throw new UpstreamError("no_visitor_address");
  }
  const passed = await checkChallenge(
    body.token,
    address,
    site.hostname,
    env,
    timeoutMs,
  );
  if (!passed) {
    return "challenge_failed";
  }
  return {
    incident_id: body.incidentId,
    idempotency_key: key,
    visitor_address: address,
    challenge_sha256: await sha256(body.token),
  };
}

async function readLimited(request: Request): Promise<string> {
  const reader = (
    request.body as ReadableStream<Uint8Array> | null
  )?.getReader();
  if (reader === undefined) {
    return "";
  }
  const decoder = new TextDecoder();
  let size = 0;
  let text = "";
  for (;;) {
    const chunk = await reader.read();
    if (chunk.done) {
      return text + decoder.decode();
    }
    size += chunk.value.length;
    if (size > MAX_BODY_BYTES) {
      await reader.cancel();
      return "";
    }
    text += decoder.decode(chunk.value, { stream: true });
  }
}

function parse(
  text: string,
): { incidentId: string; token: string } | undefined {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return undefined;
  }
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return undefined;
  }
  const {
    incident_id: incidentId,
    turnstile_token: token,
    ...rest
  } = value as Record<string, unknown>;
  const isValid =
    Object.keys(rest).length === 0 &&
    typeof incidentId === "string" &&
    INCIDENT_ID.test(incidentId) &&
    typeof token === "string" &&
    token.length > 0 &&
    token.length <= MAX_TOKEN_CHARS;
  return isValid ? { incidentId, token } : undefined;
}

async function sha256(text: string): Promise<string> {
  const digest = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(text),
  );
  return Array.from(new Uint8Array(digest), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}
