import { StatusPanel } from "./StatusPanel";

export function App() {
  return (
    <main className="mx-auto max-w-xl px-4 py-12 sm:py-20">
      <h1 className="text-4xl font-bold tracking-tight">NightShift</h1>
      <p className="mt-4 text-lg text-slate-700 dark:text-slate-200">
        NightShift will investigate outages in a microservices app, find the
        root cause, show the evidence and propose a fix for a person to approve.
      </p>
      <p className="mt-4 mb-10 font-medium">Phase 0: foundation only</p>
      <StatusPanel />
      <p className="mt-10 text-sm text-slate-700 dark:text-slate-200">
        Live runs will use Google&apos;s free Gemini API. Google may use the
        text it gets to improve its products, and people may read it. All of it
        is synthetic: it comes from a made-up shop and holds nothing about you.
      </p>
    </main>
  );
}
