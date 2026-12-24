// The _headers file covers only the static files, so every /api response gets its
// security headers here (SEC-14).
const SECURITY_HEADERS = {
  "Cache-Control": "no-store",
  "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
  "Cross-Origin-Resource-Policy": "same-origin",
  "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
  "Referrer-Policy": "no-referrer",
  "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
  "X-Content-Type-Options": "nosniff",
};

const ERRORS = {
  not_found: { status: 404, message: "Not found." },
  invalid_request: { status: 422, message: "Invalid request." },
  forbidden: { status: 403, message: "Access denied." },
  challenge_failed: {
    status: 403,
    message: "The visitor check failed. Try again.",
  },
  region_unavailable: {
    status: 403,
    message:
      "Live runs aren't available where you are. Watch a recorded one instead.",
  },
  bad_gateway: { status: 502, message: "The API is unavailable." },
};

export function newRequestId(): string {
  return crypto.randomUUID().replaceAll("-", "");
}

export function jsonResponse(
  status: number,
  body: BodyInit,
  requestId: string,
): Response {
  return new Response(body, {
    status,
    headers: {
      ...SECURITY_HEADERS,
      "Content-Type": "application/json",
      "X-Request-ID": requestId,
    },
  });
}

/** Make an error in the same format as the API (SEC-16). */
export function errorResponse(
  code: keyof typeof ERRORS,
  requestId: string = newRequestId(),
): Response {
  const { status, message } = ERRORS[code];
  const body = JSON.stringify({ code, message, request_id: requestId });
  return jsonResponse(status, body, requestId);
}
