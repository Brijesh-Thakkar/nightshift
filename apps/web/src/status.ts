import * as v from "valibot";

import type { components } from "./api-types";

type StatusResponse = components["schemas"]["StatusResponse"];

export type Status =
  | { readonly state: "loading" }
  | {
      readonly state: "working";
      readonly version: string;
      readonly commit: string;
      readonly schemaRevision: string;
    }
  | {
      readonly state: "database_unavailable";
      readonly version: string;
      readonly commit: string;
    }
  | { readonly state: "unreachable" };

const TIMEOUT_MS = 10_000;
const ShortText = v.pipe(v.string(), v.maxLength(100));

// The generated types describe the answer at build time. This checks the real one.
const StatusSchema: v.GenericSchema<StatusResponse> = v.strictObject({
  service: v.literal("nightshift-api"),
  version: ShortText,
  commit: v.pipe(v.string(), v.regex(/^(dev|[0-9a-f]{7,40})$/)),
  database: v.picklist(["ok", "unavailable"]),
  schema_revision: v.nullable(ShortText),
});

/** Ask the API for its status. Any failure counts as unreachable. */
export async function loadStatus(signal: AbortSignal): Promise<Status> {
  try {
    const response = await fetch("/api/v1/status", {
      cache: "no-store",
      credentials: "omit",
      redirect: "error",
      signal: AbortSignal.any([signal, AbortSignal.timeout(TIMEOUT_MS)]),
    });
    if (!response.ok) {
      return { state: "unreachable" };
    }
    const answer = v.parse(StatusSchema, await response.json());
    if (answer.database === "unavailable") {
      return {
        state: "database_unavailable",
        version: answer.version,
        commit: answer.commit,
      };
    }
    if (answer.schema_revision === null) {
      return { state: "unreachable" };
    }
    return {
      state: "working",
      version: answer.version,
      commit: answer.commit,
      schemaRevision: answer.schema_revision,
    };
  } catch {
    return { state: "unreachable" };
  }
}
