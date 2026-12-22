import { errorResponse, jsonResponse, newRequestId } from "./responses";
import { SIGNATURE_HEADER, TIMESTAMP_HEADER, sign } from "./signature";

export const TIMEOUT_MS = 8000;
export const MAX_RESPONSE_BYTES = 64 * 1024;

/** The only requests that reach the API: a method and an exact path. */
const ALLOWED = new Set(["GET /api/v1/status"]);

type Failure =
  | "bad_settings"
  | "network_error"
  | "timeout"
  | "redirect"
  | "signature_refused"
  | "not_json"
  | "too_large";

/** A failed call. The reason goes to the log and never to the visitor. */
class UpstreamError extends Error {
  readonly reason: Failure;

  constructor(reason: Failure) {
    super(reason);
    this.reason = reason;
  }
}

export async function handleApi(
  request: Request,
  env: Env,
  timeoutMs: number = TIMEOUT_MS,
): Promise<Response> {
  const { pathname, search } = new URL(request.url);
  const target = pathname + search;
  if (!ALLOWED.has(`${request.method} ${target}`)) {
    return errorResponse("not_found");
  }
  try {
    return await callApi(request.method, target, env, timeoutMs);
  } catch (error) {
    const requestId = newRequestId();
    const reason =
      error instanceof UpstreamError ? error.reason : "unexpected_error";
    // Only the reason: an error message could hold the API's address.
    console.error(
      JSON.stringify({
        event: "api call failed",
        reason,
        request_id: requestId,
      }),
    );
    return errorResponse("bad_gateway", requestId);
  }
}

/** Takes no client headers, so none can be passed on by mistake. */
async function callApi(
  method: string,
  target: string,
  env: Env,
  timeoutMs: number,
): Promise<Response> {
  const origin = parseOrigin(env.API_ORIGIN);
  const timestamp = Math.floor(Date.now() / 1000);
  const signature = await sign(env.EDGE_HMAC_KEY, {
    timestamp,
    method,
    target,
    body: new Uint8Array(),
  }).catch(() => {
    throw new UpstreamError("bad_settings");
  });

  const signal = AbortSignal.timeout(timeoutMs);
  const response = await fetch(origin + target, {
    method,
    headers: {
      [TIMESTAMP_HEADER]: String(timestamp),
      [SIGNATURE_HEADER]: signature,
    },
    redirect: "manual",
    signal,
  }).catch(() => {
    throw new UpstreamError(signal.aborted ? "timeout" : "network_error");
  });
  try {
    checkAnswer(response);
    const body = await readBody(response, signal);
    return jsonResponse(response.status, body, readRequestId(response));
  } catch (error) {
    // Close the connection, and don't let a failure here hide the first one.
    await response.body?.cancel().catch(() => undefined);
    throw error;
  }
}

/** Accept only an origin, over HTTPS unless it is this machine. */
function parseOrigin(value: string): string {
  const url = URL.parse(value);
  const isSafe =
    url?.protocol === "https:" ||
    (url?.protocol === "http:" && url.hostname === "127.0.0.1");
  if (!isSafe || url.origin !== value) {
    throw new UpstreamError("bad_settings");
  }
  return url.origin;
}

function checkAnswer(response: Response): void {
  if (response.status >= 300 && response.status < 400) {
    throw new UpstreamError("redirect");
  }
  // The visitor did nothing wrong: the two keys or clocks don't match.
  if (response.status === 401) {
    throw new UpstreamError("signature_refused");
  }
  // The API always answers in JSON. Anything else came from something in between.
  const type = response.headers.get("Content-Type") ?? "";
  if (!/^application\/json(;|$)/i.test(type)) {
    throw new UpstreamError("not_json");
  }
}

/** Read the body within the size and time limits. */
async function readBody(
  response: Response,
  signal: AbortSignal,
): Promise<Uint8Array<ArrayBuffer>> {
  const body = new Uint8Array(MAX_RESPONSE_BYTES);
  let size = 0;
  if (response.body === null) {
    return body.slice(0, 0);
  }
  const reader = (response.body as ReadableStream<Uint8Array>).getReader();
  const timedOut = new Promise<never>((_resolve, reject) => {
    const stop = () => {
      reject(new UpstreamError("timeout"));
    };
    if (signal.aborted) stop();
    signal.addEventListener("abort", stop, { once: true });
  });
  try {
    for (;;) {
      const chunk = await Promise.race([
        reader.read().catch(() => {
          throw new UpstreamError(signal.aborted ? "timeout" : "network_error");
        }),
        timedOut,
      ]);
      if (chunk.done) {
        return body.slice(0, size);
      }
      if (size + chunk.value.length > MAX_RESPONSE_BYTES) {
        throw new UpstreamError("too_large");
      }
      body.set(chunk.value, size);
      size += chunk.value.length;
    }
  } finally {
    // Lets the caller cancel the body.
    reader.releaseLock();
  }
}

function readRequestId(response: Response): string {
  const id = response.headers.get("X-Request-ID") ?? "";
  return /^[0-9a-f]{32}$/.test(id) ? id : newRequestId();
}
