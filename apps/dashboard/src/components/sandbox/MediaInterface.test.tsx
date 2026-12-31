import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MediaInterface } from "./MediaInterface";

vi.mock("@/lib/tokenStore", () => ({ getToken: () => "sandbox-token" }));

const deployment = {
  id: "one", name: "test", modelName: "test", model_type: "image_generation", endpointUrl: "", status: "READY",
};

afterEach(() => vi.unstubAllGlobals());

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

  it("forwards video duration, aspect ratio and input image", async () => {
    const request = vi.fn().mockResolvedValue(Response.json({ video_url: "https://example.org/movie.mp4" }));
    vi.stubGlobal("fetch", request);
    const { container } = render(<MediaInterface kind="video" deployment={deployment} />);
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "clouds" } });
    fireEvent.change(screen.getByLabelText("Reference image URL"), { target: { value: "https://example.org/sky.png" } });
    fireEvent.click(screen.getByText("Settings"));
    fireEvent.change(screen.getByLabelText("Duration (seconds)"), { target: { value: "12" } });
    fireEvent.change(screen.getByLabelText("Size"), { target: { value: "1280x720" } });
    fireEvent.click(screen.getByRole("button", { name: "Generate video" }));
    await waitFor(() => expect(container.querySelector("video")).toHaveAttribute("src", "https://example.org/movie.mp4"));
    expect(request.mock.calls[0][0]).toMatch(/\/v1\/videos\/generations$/);
    expect(JSON.parse(request.mock.calls[0][1].body)).toMatchObject({
      prompt: "clouds", seconds: 12, size: "1280x720", input_reference: "https://example.org/sky.png",
    });
  });
});
