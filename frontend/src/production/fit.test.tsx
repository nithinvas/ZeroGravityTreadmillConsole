import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { FitList } from "./fit";

/**
 * jsdom lays nothing out, so the list's box and its rows are given sizes here:
 * a 300 px box and 50 px rows with 10 px gaps hold five rows.
 */

const items = Array.from({ length: 12 }, (_, i) => ({ id: `p${i + 1}`, name: `Patient ${i + 1}` }));

beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(function (this: HTMLElement) {
    return this.classList.contains("fit-list-body") ? 300 : 0;
  });
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(function (this: HTMLElement) {
    return this.classList.contains("fit-list-body") ? 800 : 0;
  });
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    const h = this.classList.contains("fit-row") ? 50 : 0;
    return { height: h, width: 800, top: 0, left: 0, right: 800, bottom: h, x: 0, y: 0, toJSON: () => ({}) } as DOMRect;
  });
});

afterEach(() => vi.restoreAllMocks());

const list = (resetKey?: string) => (
  <FitList items={items} keyOf={(p) => p.id} render={(p) => <span>{p.name}</span>} resetKey={resetKey} />
);

it("shows only as many rows as fit, and pages through the rest", () => {
  render(list());
  expect(screen.getByText("Patient 5")).toBeInTheDocument();
  expect(screen.queryByText("Patient 6")).toBeNull();
  expect(screen.getByText("1 / 3")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Previous page" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Next page" }));
  expect(screen.getByText("Patient 6")).toBeInTheDocument();
  expect(screen.queryByText("Patient 5")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Next page" }));
  expect(screen.getByText("Patient 12")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Next page" })).toBeDisabled();
});

it("goes back to the first page when the search changes", () => {
  const { rerender } = render(list("a"));
  fireEvent.click(screen.getByRole("button", { name: "Next page" }));
  expect(screen.getByText("2 / 3")).toBeInTheDocument();
  rerender(list("ab"));
  expect(screen.getByText("1 / 3")).toBeInTheDocument();
});

it("shows no pager when everything fits", () => {
  render(<FitList items={items.slice(0, 3)} keyOf={(p) => p.id} render={(p) => <span>{p.name}</span>} />);
  expect(screen.queryByRole("navigation")).toBeNull();
});
