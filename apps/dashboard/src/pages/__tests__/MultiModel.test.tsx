import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import MultiModel from "../MultiModel";

const { api, can, run } = vi.hoisted(() => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() }, can: vi.fn(), run: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ managementApi: api }));
vi.mock("@/context/AuthContext", () => ({ useAuth: () => ({ user: { org_id: "a" }, hasPermission: can }) }));
vi.mock("@/lib/modelSets", () => ({ runModelSet: run }));
const chat = ["first", "second"].map(name => ({ name, id: name, model_type: "inference", status: "READY" }));
const speech = [{ id: "speech", name: "voice", model_type: "audio_generation", status: "READY" }];
const saved = {
  id: "ab", version: 2, name: "Support", mode: "compare", primary_id: "first", secondary_id: "second",
  transcription_id: null, speech_id: null, instructions: "", max_tokens: 80, timeout_seconds: 20,
  temperature: 0.1, voice: "alloy",
};
function respond(deployments = chat) {
  api.get.mockImplementation(async (path, opts) => {
    if (path === "/model-sets") return {data: {items: [saved], total: 1}};
    return {data: {items: opts.params.get("kind") === "inference" ? deployments : speech, more: false}};
  });
}
function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><MemoryRouter><MultiModel /></MemoryRouter></QueryClientProvider>);
}
function change(name: string, value: string) {
  fireEvent.change(screen.getByLabelText(name), {target: {value}});
}
async function openSaved() {
  await screen.findByRole("option", { name: "Support" });
  change("Saved configurations", "ab");
  await waitFor(() => expect(screen.getByLabelText("Model A")).toHaveValue("first"));
}
beforeEach(() => {
  vi.resetAllMocks();
  can.mockReturnValue(true);
  respond();
});

describe("multi-model configuration", () => {
  it("only offers compatible deployments at each voice stage", async () => {
    api.get.mockImplementation(async (path, opts) => {
      if (path === "/model-sets") return { data: { items: [], total: 0 } };
      const workers = [{ ...speech[0], engine: "vllm-omni" },
        { ...speech[0], engine: "vllm", name: "recognition", id: "transcription" }];
      return { data: { items: opts.params.get("kind") === "inference" ? chat : workers, more: false } };
    });
    mount();
    await screen.findByRole("option", { name: "recognition" });
    expect(screen.getByLabelText("Speech to text")).not.toHaveTextContent("voice");
    expect(screen.getByLabelText("Text to speech")).not.toHaveTextContent("recognition");
    expect(screen.getByLabelText("Text to speech")).toHaveTextContent("voice");
  });
  it("keeps speech and chat choices separate and excludes test data from saves", async () => {
    mount();
    await screen.findByRole("option", { name: "first" });
    await waitFor(() => expect(screen.getByLabelText("Speech to text")).toHaveTextContent("voice"));
    expect(screen.getByLabelText("Speech to text")).not.toHaveTextContent("first");
    change("Speech to text", "speech");
    change("Response model", "first");
    expect(screen.getByLabelText("Text to speech")).toBeEnabled();
    change("Text to speech", "speech");
    change("Configuration name", "Reception");
    const save = screen.getByRole("button", { name: "Save configuration" });
    await waitFor(() => expect(save).toBeEnabled());
    api.post.mockImplementation(async (_, config) => ({data: {...config, id: "new", version: 1}}));
    fireEvent.click(save);
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    const [url, body] = api.post.mock.calls[0];
    expect(url).toBe("/model-sets");
    expect(body).toMatchObject({name: "Reception", primary_id: "first", speech_id: "speech", transcription_id: "speech"});
    expect(Object.keys(body).sort()).toEqual(Object.keys(saved).filter(k => !["id","version"].includes(k)).sort());
  });
  it("keeps the edit version, strips read-only fields and supports tuning", async () => {
    mount();
    await openSaved();
    change("Max output tokens", "64");
    api.put.mockResolvedValue({data: {...saved, version: 3}});
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(api.put).toHaveBeenCalledWith("/model-sets/ab", expect.objectContaining({max_tokens: 64}), {params: {version: 2}}));
    expect(api.put.mock.calls[0][1]).not.toHaveProperty("id");
    expect(api.put.mock.calls[0][1]).not.toHaveProperty("version");
  });
  it("never sends a test to an unavailable deployment and hides mutation controls for a viewer", async () => {
    can.mockReturnValue(false);
    respond(chat.slice(0, 1));
    mount();
    await openSaved();
    expect(screen.getByLabelText("Model B")).toHaveTextContent("Unavailable");
    change("Test message", "private");
    expect(screen.getByRole("button", { name: "Run test" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Save changes" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete configuration" })).toBeNull();
    expect(run).not.toHaveBeenCalled();
  });
  it("checks selected models before testing and stops on navigation", async () => {
    run.mockImplementation(async (_cfg, _items, _prompt, signal, dispatch) => {
      dispatch({stage: "primary", status: "running"});
      await new Promise<void>(resolve => signal.addEventListener("abort", () => resolve()));
    });
    const page = mount();
    await openSaved();
    change("Test message", "Test");
    fireEvent.click(screen.getByRole("button", {name:"Run test"}));
    await waitFor(() => expect(run).toHaveBeenCalledTimes(1));
    const [config, items, message, signal] = run.mock.calls[0];
    expect([config.mode, items.length, message]).toEqual(["compare", 2, "Test"]);
    page.unmount();
    expect(signal.aborted).toBe(true);
  });
});
