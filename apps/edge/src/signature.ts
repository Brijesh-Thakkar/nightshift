// The signature on each request to the API (SEC-05). docs/edge-signature.md
// defines it. Change that page and the shared examples first.

export const TIMESTAMP_HEADER = "X-Edge-Timestamp";
export const SIGNATURE_HEADER = "X-Edge-Signature";

export interface Signable {
  /** Unix time in whole seconds. */
  timestamp: number;
  method: string;
  /** The raw path and query, exactly as sent. Never decode it. */
  target: string;
  body: Uint8Array<ArrayBuffer>;
}

const ALGORITHM = { name: "HMAC", hash: "SHA-256" };

export async function sign(key: string, request: Signable): Promise<string> {
  const { timestamp, method, target, body } = request;
  const bodyHash = toHex(await crypto.subtle.digest("SHA-256", body));
  const message = ["v1", timestamp, method, target, bodyHash].join("\n");
  const hmacKey = await crypto.subtle.importKey(
    "raw",
    parseKey(key),
    ALGORITHM,
    false,
    ["sign"],
  );
  return toHex(
    await crypto.subtle.sign(
      ALGORITHM,
      hmacKey,
      new TextEncoder().encode(message),
    ),
  );
}

function parseKey(hex: string): Uint8Array<ArrayBuffer> {
  if (!/^[0-9a-fA-F]{64}$/.test(hex)) {
    throw new Error("the signing key must be 64 hex characters");
  }
  const pairs = hex.match(/../g) ?? [];
  return Uint8Array.from(pairs, (pair) => parseInt(pair, 16));
}

function toHex(buffer: ArrayBuffer): string {
  return Array.from(new Uint8Array(buffer), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}
