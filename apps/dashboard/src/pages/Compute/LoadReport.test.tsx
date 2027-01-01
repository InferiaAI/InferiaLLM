import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import Capacity from "./Capacity";
import { readReport } from "./readLoadReport";

const checks = {
  schedule: true, sample_size: true, success: true, integrity: true, first_text: true,
  completion: true, decode: true, coverage: true, accounting: true,
};
const run = {
  target_rps: 2, deployment_id: "test", passed: true, checks, gateway: { successful_requests: 104 },
  scheduled: 104, attempted: 104, success: 104, dropped: 0, on_time: 103, seconds: 52, elapsed_seconds: 52,
};
const report = {
  format: "inferia.load.v1", deployment_id: "test", repeats: 2, rates: [2, 3], passed: false,
  highest_passed_rps: 2, on_time_rps_floor: 1.980769,
  runs: [run, { ...run, on_time: 104 }, { ...run, target_rps: 3, passed: false }],
};

describe("Load test results", () => {
  it("uses the slower repeat and stops before the missed rate", () => {
    expect(readReport(JSON.stringify(report))).toEqual({ tested: 2, missed: 3, rate: 1.980769 });
    expect(readReport(JSON.stringify({ ...report, runs: report.runs.slice(0, 2),
      rates: [2], passed: true }))).toEqual({ tested: 2, missed: null, rate: 1.980769 });
  });

  it.each([
    { deployment_id: "unrelated" }, { format: "other" }, { rates: [2, 2] },
    { on_time_rps_floor: 2 }, { runs: [run] }, { repeats: 0 }, { passed: true },
    { runs: [{ ...run, checks: { ...checks, accounting: false } }, ...report.runs.slice(1)] },
    { runs: [{ ...run, dropped: 1 }, ...report.runs.slice(1)] },
  ])("rejects an inconsistent report", patch => {
    expect(() => readReport(JSON.stringify({ ...report, ...patch }))).toThrow();
  });

  it("only applies the selected value and clears it with the plan", async () => {
    render(<Capacity />);
    fireEvent.click(screen.getByText("Use a load test"));
    const field = screen.getByLabelText("Requests/s per replica");
    const input = screen.getByLabelText("Load test report");
    const file = { text: async () => JSON.stringify(report), size: 1000 };
    fireEvent.change(input, { target: { files: [file] } });
    const apply = await screen.findByRole("button", { name: /Use 1.980769/ });
    expect(field).toHaveValue("");
    fireEvent.click(apply);
    expect(field).toHaveValue("1.980769");
    expect(screen.getByRole("textbox", { name: /Gateway requests/ })).toHaveValue("");
    fireEvent.change(input, { target: { files: [{ size: 300000 }] } });
    expect(screen.getByRole("alert")).toHaveTextContent("complete site load report");
    expect(screen.queryByRole("button", { name: /Use 1.980769/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(field).toHaveValue("");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("offers no rate when the first level fails", () => {
    const failed = { ...report, runs: [{ ...run, passed: false }],
      highest_passed_rps: null, on_time_rps_floor: null };
    expect(readReport(JSON.stringify(failed))).toEqual({ tested: null, missed: 2, rate: null });
  });
});
