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
