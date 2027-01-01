import { afterEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MediaInterface } from "./MediaInterface";

vi.mock("@/lib/tokenStore", () => ({ getToken: () => "sandbox-token" }));

const deployment = {
  id: "one", name: "test", modelName: "test", model_type: "image_generation", endpointUrl: "", status: "READY",
};

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("Sandbox media settings", () => {
  it("sends selected image options and shows each output", async () => {
    const request = vi.fn().mockResolvedValue(Response.json({ data: [{ b64_json: "YQ==" }, { b64_json: "Yg==" }] }));
    vi.stubGlobal("fetch", request);
    render(<MediaInterface kind="image" deployment={deployment} />);
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "mountains" } });
    fireEvent.click(screen.getByText("Settings"));
    fireEvent.change(screen.getByLabelText("Count"), { target: { value: "2" } });
    fireEvent.change(screen.getByLabelText("Size"), { target: { value: "512x512" } });
    fireEvent.change(screen.getByLabelText("Seed"), { target: { value: "23" } });
    fireEvent.click(screen.getByRole("button", { name: "Generate image" }));
    expect(await screen.findAllByRole("img")).toHaveLength(2);
    expect(request.mock.calls[0][0]).toMatch(/\/v1\/images\/generations$/);
    expect(JSON.parse(request.mock.calls[0][1].body)).toMatchObject({
      model: "test", prompt: "mountains", n: 2, size: "512x512", seed: 23,
    });
  });

  it("requires a prompt for video extensions and leaves it optional for edits", () => {
    render(<MediaInterface kind="video" deployment={deployment} />);
    fireEvent.click(screen.getByRole("button", { name: "Extend" }));
    expect(screen.getByLabelText("Prompt")).toBeRequired();
    expect(screen.getByLabelText("Upload video")).toBeRequired();
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    expect(screen.getByLabelText("Prompt")).not.toBeRequired();
  });

  it("uploads a reference image, returning external links without loading them", async () => {
    const request = vi.fn().mockResolvedValue(Response.json({ video_url: "https://example.org/movie.mp4" }));
    vi.stubGlobal("fetch", request);
    const { container } = render(<MediaInterface kind="video" deployment={{ ...deployment, engine: "openai" }} />);
    expect(screen.queryByRole("button", { name: "Extend" })).toBeNull();
    expect(screen.queryByLabelText("Count")).toBeNull();
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "clouds" } });
    const file = new File(["x"], "ref.png", { type: "image/png" });
    fireEvent.change(screen.getByLabelText(/Reference image/), { target: { files: [file] } });
    fireEvent.click(screen.getByText("Settings"));
    fireEvent.change(screen.getByLabelText("Duration (seconds)"), { target: { value: "12" } });
    fireEvent.change(screen.getByLabelText("Size"), { target: { value: "1280x720" } });
    fireEvent.click(screen.getByRole("button", { name: "Generate video" }));
    expect(await screen.findByRole("link", { name: /example.org/ })).toHaveAttribute("href", "https://example.org/movie.mp4");
    expect(container.querySelector("video")).toBeNull();
    expect(request.mock.calls[0][0]).toMatch(/\/v1\/videos\/generations$/);
    expect(JSON.parse(request.mock.calls[0][1].body)).toEqual({
      model: "test", n: 1, prompt: "clouds", seconds: 12, size: "1280x720", input_reference: "data:image/png;base64,eA==",
    });
  });

  it("omits unsupported options for external image models and blocks active content", async () => {
    const request = vi.fn().mockResolvedValue(Response.json({ data: [{ url: "data:image/svg+xml;base64,YQ==" }] }));
    vi.stubGlobal("fetch", request);
    render(<MediaInterface kind="image" deployment={{ ...deployment, engine: "openai" }} />);
    expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "sun" } });
    fireEvent.click(screen.getByRole("button", { name: "Generate image" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Unsupported media result");
    expect(JSON.parse(request.mock.calls[0][1].body)).toEqual({ model: "test", n: 1, prompt: "sun", size: "1024x1024" });
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("polls a signed video job at the gateway and renders base64 video as MP4", async () => {
    vi.useFakeTimers();
    const request = vi.fn().mockResolvedValueOnce(Response.json({ id: "job.signature" }))
      .mockResolvedValueOnce(Response.json({ status: "completed", data: [{ b64_json: "YQ==" }] }));
    vi.stubGlobal("fetch", request);
    render(<MediaInterface kind="video" deployment={{ ...deployment, engine: "vllm-omni" }} />);
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "sun" } });
    fireEvent.click(screen.getByRole("button", { name: "Generate video" }));
    await act(async () => { await vi.advanceTimersByTimeAsync(100); });
    fireEvent.click(screen.getByRole("button", { name: "Stop waiting" }));
    await act(async () => { await vi.advanceTimersByTimeAsync(2200); });
    expect(request).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Resume video check" }));
    await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
    expect(request).toHaveBeenCalledTimes(2);
    expect(request.mock.calls[1][0]).toMatch(/\/videos\/job\.signature\?model=test$/);
    expect(request.mock.calls[1][1]).toMatchObject({ headers: { Authorization: "Bearer sandbox-token" }, redirect: "error" });
    expect(screen.getByLabelText("Video 1")).toHaveAttribute("src", "data:video/mp4;base64,YQ==");
  });

  it("rejects unsupported input before calling the gateway", async () => {
    const request = vi.fn();
    vi.stubGlobal("fetch", request);
    render(<MediaInterface kind="video" deployment={deployment} />);
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "sun" } });
    const file = new File(["x"], "ref.svg", { type: "image/svg+xml" });
    fireEvent.change(screen.getByLabelText(/Reference image/), { target: { files: [file] } });
    fireEvent.click(screen.getByRole("button", { name: "Generate video" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("PNG, JPEG or WebP");
    expect(request).not.toHaveBeenCalled();
  });
});
