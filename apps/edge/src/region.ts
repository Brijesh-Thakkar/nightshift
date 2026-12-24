// Google's terms: "You may use only Paid Services when making API Clients available to
// users in the European Economic Area, Switzerland, or the United Kingdom."
// https://ai.google.dev/gemini-api/terms (effective 23 March 2026)
// Live runs use the free service, so they can't be started from there. Everything else
// on the site works everywhere, and the recorded runs show the same thing.

const PAID_ONLY = new Set(
  // The European Union, with the parts that have a country code of their own.
  (
    "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE " +
    "AX GF GP MF MQ RE YT " +
    // The rest of the EEA, Switzerland and the United Kingdom.
    "IS LI NO CH GB"
  ).split(" "),
);

/** An unknown place, or Tor, is refused too: it could be one of those. */
export function mayStart(country: unknown, freeTier: string): boolean {
  if (freeTier === "no") {
    return true;
  }
  return (
    typeof country === "string" &&
    /^[A-Z]{2}$/.test(country) &&
    country !== "XX" &&
    !PAID_ONLY.has(country)
  );
}
