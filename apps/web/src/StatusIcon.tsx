import type { Status } from "./status";

// Each state has its own shape, so colour is never the only sign (UI-03).
const ICONS = {
  loading: {
    colour: "text-slate-600 dark:text-slate-300 motion-safe:animate-spin",
    shape: <path d="M12 3a9 9 0 1 1-9 9" />,
  },
  working: {
    colour: "text-green-700 dark:text-green-400",
    shape: (
      <>
        <circle cx="12" cy="12" r="9" />
        <path d="m8 12.5 2.7 2.7L16 9.5" />
      </>
    ),
  },
  database_unavailable: {
    colour: "text-amber-700 dark:text-amber-300",
    shape: (
      <>
        <path d="M12 3.5 22 20.5H2Z" />
        <path d="M12 10v4.5M12 17.4v.1" />
      </>
    ),
  },
  unreachable: {
    colour: "text-red-700 dark:text-red-400",
    shape: (
      <>
        <rect x="3.5" y="3.5" width="17" height="17" rx="2" />
        <path d="m8.5 8.5 7 7m0-7-7 7" />
      </>
    ),
  },
};

export function StatusIcon({ state }: { state: Status["state"] }) {
  const { colour, shape } = ICONS[state];
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      className={`size-6 shrink-0 ${colour}`}
    >
      {shape}
    </svg>
  );
}
