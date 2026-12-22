import { expect, test } from "vitest";

import examples from "../../../packages/core/testdata/edge_signature.json";
import { sign } from "../src/signature";

test.each(examples)(
  "matches the shared example: $name",
  async ({ key, body, signature, ...rest }) => {
    const bytes = new TextEncoder().encode(body);
    expect(await sign(key, { ...rest, body: bytes })).toBe(signature);
  },
);

test.each(["", "ab".repeat(31), "ab".repeat(33), "zz".repeat(32)])(
  "refuses a key that is not 32 bytes",
  async (key) => {
    const request = {
      timestamp: 1,
      method: "GET",
      target: "/",
      body: new Uint8Array(),
    };
    await expect(sign(key, request)).rejects.toThrow("64 hex characters");
  },
);
