import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AudioInterface } from "./AudioInterface";

vi.mock("@/lib/tokenStore", () => ({ getToken: () => "sandbox-token" }));

afterEach(() => vi.unstubAllGlobals());

function renderAudio() {
  return render(<MemoryRouter><AudioInterface model="studio" /></MemoryRouter>);
}

describe("Sandbox audio", () => {
  it.each([
    ["vllm", "Speech to text", "Text to speech"],
    ["vllm-omni", "Text to speech", "Speech to text"],
  ])("only offers the supported %s worker operation", (engine, task, other) => {
    render(<MemoryRouter><AudioInterface model="studio" engine={engine} /></MemoryRouter>);
    expect(screen.getByRole("heading", { name: task })).toBeInTheDocument();
    expect(screen.queryByText(other)).toBeNull();
  });

  it("sends the recording as multipart with the deployment alias and displays the transcript", async () => {
    const request = vi.fn().mockResolvedValue(Response.json({ text: "Hello world" }));
    vi.stubGlobal("fetch", request);
    renderAudio();
    const file = new File(["test"], "test.wav", { type: "audio/wav" });
    await userEvent.upload(screen.getByLabelText(/Recording/), file);
    fireEvent.click(screen.getByRole("button", { name: "Transcribe" }));
    expect(await screen.findByText("Hello world")).toBeInTheDocument();
    const [url, { headers, body }] = request.mock.calls[0];
    expect(url).toMatch(/\/v1\/audio\/transcriptions$/);
    expect(headers.has("Content-Type")).toBe(false);
    expect(headers.get("Authorization")).toBe("Bearer sandbox-token");
    expect(body.get("model")).toBe("studio");
    expect(body.get("file")).toBe(file);
  });

  it("refuses oversized recordings before upload", async () => {
    const request = vi.fn();
    vi.stubGlobal("fetch", request);
    renderAudio();
    const file = new File(["test"], "test.wav", { type: "audio/wav" });
    Object.defineProperty(file, "size", { value: 24 * 1024 * 1024 + 1 });
    await userEvent.upload(screen.getByLabelText(/Recording/), file);
    fireEvent.click(screen.getByRole("button", { name: "Transcribe" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("24 MiB");
    expect(request).not.toHaveBeenCalled();
  });

  it("plays synthesized speech and releases the recording when switching tasks", async () => {
    const revoked = vi.fn();
    vi.stubGlobal("URL", class extends URL {
      static createObjectURL() { return "blob:recording"; }
      static revokeObjectURL = revoked;
    });
    const request = vi.fn().mockResolvedValue(new Response("audio", { headers: { "Content-Type": "audio/mpeg" } }));
    vi.stubGlobal("fetch", request);
    renderAudio();
    fireEvent.click(screen.getByRole("button", { name: "Text to speech" }));
    fireEvent.change(screen.getByLabelText("Text"), { target: { value: "Hello" } });
    fireEvent.change(screen.getByLabelText("Voice"), { target: { value: "test" } });
    fireEvent.click(screen.getByRole("button", { name: "Generate speech" }));
    await waitFor(() => {
      expect(screen.getByLabelText("Voice reply")).toHaveAttribute("src", "blob:recording");
    });
    expect(request.mock.calls[0][0]).toMatch(/\/v1\/audio\/speech$/);
    expect(JSON.parse(request.mock.calls[0][1].body)).toEqual({ input: "Hello", voice: "test", model: "studio" });
    fireEvent.click(screen.getByRole("button", { name: "Speech to text" }));
    expect(revoked).toHaveBeenCalledWith("blob:recording");
  });

  it("aborts the current request when switching tasks", async () => {
    const request = vi.fn(() => new Promise<Response>(() => {}));
    vi.stubGlobal("fetch", request);
    renderAudio();
    fireEvent.click(screen.getByRole("button", { name: "Text to speech" }));
    fireEvent.change(screen.getByLabelText("Text"), { target: { value: "Hello" } });
    fireEvent.click(screen.getByRole("button", { name: "Generate speech" }));
    fireEvent.click(screen.getByRole("button", { name: "Speech to text" }));
    expect(vi.mocked(fetch).mock.calls[0][1]?.signal?.aborted).toBe(true);
  });
});
