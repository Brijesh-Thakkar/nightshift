import { cloudflareTest } from "@cloudflare/vitest-plugin";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [
    cloudflareTest({
      wrangler: { configPath: "./wrangler.jsonc" },
      // These replace any local .dev.vars, so tests never use a real value.
      miniflare: {
        bindings: {
          API_ORIGIN: "https://api.example.test",
          EDGE_HMAC_KEY: "ab".repeat(32),
          TURNSTILE_ORIGIN: "https://challenge.example.test",
          LLM_FREE_TIER: "yes",
          TURNSTILE_SECRET_KEY: "test-turnstile-secret",
        },
      },
    }),
  ],
});
