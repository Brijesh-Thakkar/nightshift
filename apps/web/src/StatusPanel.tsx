import type { Status } from "./status";
import { StatusIcon } from "./StatusIcon";
import { useStatus } from "./useStatus";

const MESSAGES: Record<Status["state"], string> = {
  loading: "Checking the live status.",
  working: "The API and the database are working.",
  database_unavailable: "The API is working, but its database is unavailable.",
  unreachable: "The API can't be reached.",
};

function describe(status: Status): { term: string; value: string }[] {
  const [api, commit, database, revision] = values(status);
  return [
    { term: "API", value: api },
    { term: "Commit", value: commit },
    { term: "Database", value: database },
    { term: "Schema revision", value: revision },
  ];
}

function values(status: Status): [string, string, string, string] {
  switch (status.state) {
    case "loading":
      return ["Checking", "Checking", "Checking", "Checking"];
    case "working":
      return [
        `Working, version ${status.version}`,
        shorten(status.commit),
        "Working",
        status.schemaRevision,
      ];
    case "database_unavailable":
      return [
        `Working, version ${status.version}`,
        shorten(status.commit),
        "Unavailable",
        "Unknown",
      ];
    case "unreachable":
      return ["Unreachable", "Unknown", "Unknown", "Unknown"];
  }
}

/** The first seven characters, as git shows it. */
function shorten(commit: string): string {
  return commit.slice(0, 7);
}

export function StatusPanel() {
  const { status, checkAgain } = useStatus();
  return (
    <section
      aria-labelledby="status-heading"
      className="rounded-lg border border-slate-300 p-4 sm:p-6 dark:border-slate-700"
    >
      <h2 id="status-heading" className="text-lg font-semibold">
        Live status
      </h2>
      <div data-summary className="mt-3 flex items-start gap-3">
        <StatusIcon state={status.state} />
        {/* Always in the page, so screen readers announce each change. */}
        <p role="status" className="min-w-0">
          {MESSAGES[status.state]}
        </p>
      </div>
      <dl className="mt-4 divide-y divide-slate-200 border-y border-slate-200 dark:divide-slate-800 dark:border-slate-800">
        {describe(status).map(({ term, value }) => (
          <div
            key={term}
            className="flex flex-wrap justify-between gap-x-4 py-2.5"
          >
            <dt className="text-slate-600 dark:text-slate-300">{term}</dt>
            <dd className="min-w-0 font-medium wrap-anywhere">{value}</dd>
          </div>
        ))}
      </dl>
      <button
        type="button"
        onClick={checkAgain}
        className="mt-5 min-h-11 cursor-pointer rounded-md border border-slate-500 px-4 font-medium hover:bg-slate-100 focus-visible:outline-3 focus-visible:outline-offset-2 focus-visible:outline-indigo-700 dark:border-slate-400 dark:hover:bg-slate-800 dark:focus-visible:outline-indigo-300"
      >
        Check again
      </button>
    </section>
  );
}
