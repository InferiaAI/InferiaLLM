import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import Capacity from "./Capacity";

const field = (label: RegExp) => screen.getByRole("textbox", { name: label });
const change = (label: RegExp, value: string) => fireEvent.change(field(label), { target: { value } });
const load = () => fireEvent.click(screen.getByRole("button", { name: "Load 800-GPU example" }));

describe("Capacity planner", () => {
  it("starts empty and reports layout without inventing model throughput or user counts", () => {
    render(<Capacity />);
    for (const input of screen.getAllByRole("textbox")) expect(input).toHaveValue("");
    expect(screen.getByRole("status")).toHaveTextContent("Enter the host layout");
    change(/Total hosts/, "4");
    change(/GPUs per host/, "8");
    change(/GPUs per replica/, "3");
    change(/Hosts held in reserve/, "1");
    const output = screen.getByRole("status");
    expect(output).toHaveTextContent("6 model replicas");
    expect(output).toHaveTextContent("18 of 32 GPUs usable · 8 reserved · 6 stranded");
    expect(output).toHaveTextContent("Enter measured replica throughput");
    expect(output).not.toHaveTextContent("Active users");
    change(/Requests\/s per replica/, "2");
    change(/Target utilization/, "75");
    expect(screen.getByText("9")).toBeInTheDocument();
    expect(output).toHaveTextContent("Gateway capacity is unknown");
    expect(output).not.toHaveTextContent("Active users");
  });

  it("requires an explicit example choice, applies utilization once and can be cleared by keyboard", async () => {
    const user = userEvent.setup();
    render(<Capacity />);
    await user.tab();
    await user.keyboard("{Enter}");
    expect(screen.getByText(/Hypothetical example/)).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("190 model replicas");
    expect(screen.getByText("320")).toBeInTheDocument();
    expect(screen.getByText("6,400")).toBeInTheDocument();
    expect(screen.getByText(/Gateway throughput limits/)).toBeInTheDocument();
    change(/Gateway requests/, "500");
    expect(screen.getByText(/Model throughput limits/)).toBeInTheDocument();
    expect(screen.getByText("380")).toBeInTheDocument();
    expect(screen.getByText("7,600")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.queryByText(/Hypothetical example/)).toBeNull();
    expect(screen.queryByText("7,600")).toBeNull();
    expect(field(/Total hosts/)).toHaveValue("");
  });

  it("uses exact fractional rates and rounds the active-user estimate down", () => {
    render(<Capacity />);
    load();
    change(/Total hosts/, "1");
    change(/Hosts held in reserve/, "0");
    change(/GPUs per replica/, "8");
    change(/Requests\/s per replica/, "0.29");
    change(/Target utilization/, "100");
    change(/Peak requests/, "0.3");
    expect(screen.getByText("1 model replica")).toBeInTheDocument();
    expect(screen.getByText("58")).toBeInTheDocument();
    change(/Peak requests/, "2");
    expect(screen.getByText("8")).toBeInTheDocument();
    change(/Peak requests/, "60");
    expect(screen.getByText("0")).toBeInTheDocument();
  });

  it.each([
    [/Total hosts/, "0"], [/GPUs per host/, "3.5"], [/GPUs per replica/, "9"],
    [/Hosts held in reserve/, "100"], [/Target utilization/, "101"],
    [/Requests\/s per replica/, "-1"], [/Peak requests/, "0"], [/Gateway requests/, "1e10"],
  ] as const)("identifies invalid %s and removes outdated user estimates", (key, value) => {
    render(<Capacity />);
    load();
    change(key, value);
    expect(field(key)).toHaveAttribute("aria-invalid", "true");
    expect(field(key)).toHaveAccessibleDescription(/.+/);
    expect(screen.queryByText(/Active users in the peak minute/)).toBeNull();
  });
});

describe("Daily costs and revenue", () => {
  function openExample() {
    render(<Capacity />);
    load();
    const toggle = screen.getByText("Daily costs and revenue");
    expect(toggle.closest("details")).not.toHaveAttribute("open");
    fireEvent.click(toggle);
    return screen.getByRole("region", { name: "24-hour estimate" });
  }

  it("estimates a day of paid traffic and clears both the price and capacity assumptions", () => {
    const daily = openExample();
    expect(daily).toHaveTextContent("GPU-hours19,200");
    expect(daily).toHaveTextContent("Paid requests/s served192");
    expect(daily).toHaveTextContent("Fleet cost$34,560.00");
    expect(daily).toHaveTextContent("Revenue$41,472.00");
    expect(daily).toHaveTextContent("Revenue less cost$6,912.00");
    expect(daily).toHaveTextContent("Cost per 1M total tokens$1.6667");
    expect(daily).toHaveTextContent("Break-even share of peak50%");
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(field(/Cost per GPU-hour/)).toHaveValue("");
    expect(daily).toHaveTextContent("Complete the peak estimate");
    expect(daily).not.toHaveTextContent("Revenue");
  });

  it("caps sales at planned throughput and includes reserved and stranded devices in cost", () => {
    const daily = openExample();
    change(/GPUs per replica/, "3");
    change(/Gateway requests/, "200");
    expect(screen.getByRole("status")).toHaveTextContent("40 reserved · 190 stranded");
    expect(daily).toHaveTextContent("Demand exceeds");
    expect(daily).toHaveTextContent("Paid requests/s served160");
    expect(daily).toHaveTextContent("Fleet cost$34,560.00");
    expect(daily).toHaveTextContent("Revenue less cost$0.00");
    expect(daily).toHaveTextContent("Break-even share of peak100%");
    change(/Gateway requests/, "199.999999");
    expect(daily).toHaveTextContent("Paid requests/s served159.9999992");
    expect(daily).toHaveTextContent("Loss under $0.01");
    expect(daily).toHaveTextContent("Out of reach");
    expect(daily).toHaveTextContent("cannot cover");
  });

  it("preserves fleet costs and distinguishes zero demand from zero pricing", () => {
    const daily = openExample();
    change(/Average paid/, "0");
    change(/Cost per GPU-hour/, "2");
    expect(daily).toHaveTextContent("Revenue less cost−$38,400.00");
    expect(daily).toHaveTextContent("No sales");
    expect(daily).toHaveTextContent("Break-even share of peak55.56%");
    change(/Average paid/, "192");
    change(/Price per 1M input/, "0");
    change(/Price per 1M output/, "0");
    expect(daily).toHaveTextContent("Revenue$0.00");
    expect(daily).toHaveTextContent("Out of reach");
    expect(daily).not.toHaveTextContent("No sales");
    change(/Gateway requests/, "");
    expect(daily).toHaveTextContent("Gateway capacity is unknown");
  });

  it("rounds combined input and output charges up once per request like hosted chat", () => {
    const daily = openExample();
    change(/Price per 1M input/, ".000001");
    change(/Price per 1M output/, ".000001");
    // 192 × 86,400 requests at one microdollar each.
    expect(daily).toHaveTextContent("Revenue$16.59");
  });

  it.each([
    [/Average paid/, "-1"], [/Cost per GPU-hour/, "0"], [/Input tokens per/, "2.7"],
    [/Input tokens per/, "10000001"], [/Output tokens per/, "1000001"],
    [/Output tokens per/, "0"], [/Price per 1M input/, ".0000001"], [/Price per 1M output/, "10000.01"],
  ] as const)("rejects invalid %s without affecting the peak estimate", (label, value) => {
    const daily = openExample();
    change(label, value);
    expect(field(label)).toHaveAttribute("aria-invalid", "true");
    expect(field(label)).toHaveAccessibleDescription(/.+/);
    expect(daily).not.toHaveTextContent("Revenue less cost");
    expect(screen.getByText("320")).toBeInTheDocument();
    change(label, "");
    expect(daily).toHaveTextContent("Enter all six values");
  });
});
