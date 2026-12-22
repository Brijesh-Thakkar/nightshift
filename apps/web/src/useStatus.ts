import { useEffect, useState } from "react";

import { type Status, loadStatus } from "./status";

const LOADING: Status = { state: "loading" };

/** Load the status once, and again each time `checkAgain` is called. */
export function useStatus(): { status: Status; checkAgain: () => void } {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState({ attempt: -1, status: LOADING });

  useEffect(() => {
    const controller = new AbortController();
    void loadStatus(controller.signal).then((status) => {
      // A newer check may have replaced this one.
      if (!controller.signal.aborted) {
        setResult({ attempt, status });
      }
    });
    return () => {
      controller.abort();
    };
  }, [attempt]);

  return {
    status: result.attempt === attempt ? result.status : LOADING,
    checkAgain: () => {
      setAttempt((number) => number + 1);
    },
  };
}
