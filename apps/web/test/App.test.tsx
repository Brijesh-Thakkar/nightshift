import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import axe from "axe-core";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { App } from "../src/App";

const WORKING = {
  service: "nightshift-api",
  version: "0.0.0",
  commit: "0123456789abcdef0123456789abcdef01234567",
  database: "ok",
  schema_revision: "0001",
};
const NO_DATABASE = {
  ...WORKING,
  database: "unavailable",
  schema_revision: null,
};

const request = vi.fn<typeof fetch>();

beforeEach(() => {
  request.mockReset();
  vi.stubGlobal("fetch", request);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function answer(body: unknown): void {
  request.mockImplementation(() =>
    Promise.resolve(new Response(JSON.stringify(body))),
  );
}

const STATES = {
  loading: {
    setUp: () => {
      request.mockImplementation(() => new Promise(() => undefined));
    },
    message: "Checking the live status.",
    values: ["Checking", "Checking", "Checking", "Checking"],
  },
  working: {
    setUp: () => {
      answer(WORKING);
    },
    message: "The API and the database are working.",
    values: ["Working, version 0.0.0", "0123456", "Working", "0001"],
  },
  database_unavailable: {
    setUp: () => {
      answer(NO_DATABASE);
    },
    message: "The API is working, but its database is unavailable.",
    values: ["Working, version 0.0.0", "0123456", "Unavailable", "Unknown"],
  },
  unreachable: {
    setUp: () => {
      request.mockRejectedValue(new TypeError("Failed to fetch"));
    },
    message: "The API can't be reached.",
    values: ["Unreachable", "Unknown", "Unknown", "Unknown"],
  },
};
const NAMES = Object.keys(STATES) as (keyof typeof STATES)[];

async function show(name: keyof typeof STATES): Promise<HTMLElement> {
  STATES[name].setUp();
  const { container } = render(<App />);
  await screen.findByText(STATES[name].message);
  return container;
}

test("says what NightShift is and that only the foundation exists", async () => {
  await show("loading");
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(
    "NightShift",
  );
  expect(screen.getByText("Phase 0: foundation only")).toBeDefined();
  expect(screen.getByText(/^NightShift will investigate/)).toBeDefined();
  expect(
    screen.getByText(/Google may use the text .* All of it is synthetic/),
  ).toBeDefined();
});

test.each(NAMES)("describes the state in words: %s", async (name) => {
  await show(name);
  const terms = screen.getAllByRole("term").map((item) => item.textContent);
  const values = screen
    .getAllByRole("definition")
    .map((item) => item.textContent);
  expect(terms).toEqual(["API", "Commit", "Database", "Schema revision"]);
  expect(values).toEqual(STATES[name].values);
});

test("uses a different icon shape for each state", async () => {
  const shapes = new Set<string>();
  for (const name of NAMES) {
    const container = await show(name);
    const icon = container.querySelector("[data-summary] svg");
    expect(icon?.getAttribute("aria-hidden")).toBe("true");
    shapes.add(icon?.innerHTML ?? "");
    cleanup();
  }
  expect(shapes.size).toBe(NAMES.length);
  expect(shapes).not.toContain("");
});

test("announces a change in the same live region", async () => {
  await show("unreachable");
  const region = screen.getByRole("status");
  expect(region.textContent).toBe(STATES.unreachable.message);

  answer(WORKING);
  fireEvent.click(screen.getByRole("button", { name: "Check again" }));
  expect(region.textContent).toBe(STATES.loading.message);
  await screen.findByText(STATES.working.message);
  expect(screen.getByRole("status")).toBe(region);
  expect(region.textContent).toBe(STATES.working.message);
});

test("keeps focus on the button while checking again", async () => {
  await show("working");
  const button = screen.getByRole("button", { name: "Check again" });
  button.focus();
  fireEvent.click(button);
  expect(document.activeElement).toBe(button);
});

test("ignores the answer to an older check", async () => {
  let answerFirst: (response: Response) => void = () => undefined;
  request.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        answerFirst = resolve;
      }),
  );
  render(<App />);
  answer(WORKING);
  fireEvent.click(screen.getByRole("button", { name: "Check again" }));
  await screen.findByText(STATES.working.message);
  answerFirst(new Response(JSON.stringify(NO_DATABASE)));
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(screen.getByRole("status").textContent).toBe(STATES.working.message);
});

test("shows values as text, never as HTML", async () => {
  const markup = "<img src=x onerror=alert(1)>";
  answer({ ...WORKING, version: markup, schema_revision: markup });
  const { container } = render(<App />);
  await screen.findByText(markup);
  expect(container.querySelector("img")).toBeNull();
});

test.each(NAMES)("has no accessibility errors: %s", async (name) => {
  const container = await show(name);
  // jsdom has no layout, so contrast is not checked here.
  const result = await axe.run(container, {
    rules: { "color-contrast": { enabled: false } },
  });
  expect(result.violations.map(({ id }) => id)).toEqual([]);
});
