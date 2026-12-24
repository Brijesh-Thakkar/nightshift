// Ask Cloudflare if a visitor passed the bot check (SEC-30).
// https://developers.cloudflare.com/turnstile/get-started/server-side-validation/

import { UpstreamError, parseOrigin } from "./proxy";

/** The page gives the widget this name, so a token from another form is refused. */
export const ACTION = "start_run";

export async function checkChallenge(
  token: string,
  address: string,
  hostname: string,
  env: Env,
  timeoutMs: number,
): Promise<boolean> {
  const origin = parseOrigin(env.TURNSTILE_ORIGIN);
  if (!env.TURNSTILE_SECRET_KEY) {
    throw new UpstreamError("bad_settings");
  }
  let answer: unknown;
  try {
    const response = await fetch(`${origin}/turnstile/v0/siteverify`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        secret: env.TURNSTILE_SECRET_KEY,
        response: token,
        remoteip: address,
      }),
      redirect: "manual",
      signal: AbortSignal.timeout(timeoutMs),
    });
    answer = await response.json();
  } catch {
    // Nobody gets in while it is down. The recorded runs still play.
    throw new UpstreamError("challenge_unavailable");
  }
  const found = answer as {
    success?: unknown;
    hostname?: unknown;
    action?: unknown;
  } | null;
  return (
    found?.success === true &&
    found.hostname === hostname &&
    found.action === ACTION
  );
}
