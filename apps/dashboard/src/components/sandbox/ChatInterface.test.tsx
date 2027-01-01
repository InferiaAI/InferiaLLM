import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, cleanup, act, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ChatInterface, ChatMessageItem } from "./ChatInterface";
import { loadChat, saveChat, type ChatMessage } from "@/lib/sandboxChatStore";

vi.mock("@/lib/tokenStore", () => ({ getToken: () => "test-token" }));

const deployment = { threadId: "dep-1", modelName: "test-model" };

function okResponse(content: string, reasoning?: string) {
  return {
    ok: true,
    json: async () => ({
      choices: [{ message: { content, reasoning_content: reasoning } }],
      usage: { completion_tokens: 12 },
    }),
  } as Response;
}

function lastRequestBody(fetchMock: ReturnType<typeof vi.fn>) {
  const call = fetchMock.mock.calls.at(-1);
  return JSON.parse((call?.[1] as RequestInit).body as string);
}

beforeEach(() => sessionStorage.clear());
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("ChatInterface", () => {
  it("applies settings and assembles a streamed reply once across chunk boundaries", async () => {
    const data = [
      'data: {"choices":[{"delta":{"content":"A"}}]}',
      'data: {"choices":[{"delta":{"content":"B"}}]}',
      'data: {"choices":[],"usage":{"completion_tokens":2}}',
      'data: [DONE]',
    ].join("\r\n\r\n");
    const body = new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(data.slice(0, 20)));
        controller.enqueue(new TextEncoder().encode(data.slice(20)));
        controller.close();
      },
    });
    const fetchMock = vi.fn().mockResolvedValue(new Response(body, { headers: { "content-type": "text/event-stream" } }));
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();
    render(<ChatInterface deployment={deployment} />);
    await user.click(screen.getByRole("button", { name: /settings/i }));
    fireEvent.change(screen.getByLabelText("Max tokens"), { target: { value: "128" } });
    fireEvent.change(screen.getByLabelText("Temperature"), { target: { value: "0.5" } });
    expect(screen.getByLabelText("Stream output")).toBeChecked();
    await user.click(screen.getByRole("button", { name: /settings/i }));
    await user.type(screen.getByLabelText("Message"), "hello{Enter}");
    expect(await screen.findByText("2 tokens")).toBeInTheDocument();
    expect(screen.getByText(/first text .* ms/i)).toBeInTheDocument();
    expect(lastRequestBody(fetchMock)).toMatchObject({ max_tokens: 128, temperature: 0.5, stream: true, stream_options: { include_usage: true } });
    expect(loadChat("dep-1").map(message => message.content)).toEqual(["hello", "AB"]);
    expect(loadChat("dep-1")[1].firstTextMs).toBeGreaterThanOrEqual(0);
  });

  it("fills an editable example without sending and can request a non-streaming response", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okResponse("answer"));
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();
    render(<ChatInterface deployment={deployment} />);
    await user.click(screen.getByRole("button", { name: "Short answer" }));
    const composer = screen.getByLabelText("Message");
    expect(composer).toHaveFocus();
    expect(composer).toHaveValue("Explain why the sky is blue in two sentences.");
    expect(fetchMock).not.toHaveBeenCalled();
    await user.type(composer, " Use simple words.");
    expect(screen.getByRole("button", { name: "Compare" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: /settings/i }));
    await user.click(screen.getByLabelText("Stream output"));
    await user.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("answer")).toBeInTheDocument();
    expect(lastRequestBody(fetchMock)).toMatchObject({ stream: false });
    expect(lastRequestBody(fetchMock)).not.toHaveProperty("stream_options");
    expect(screen.queryByText(/first text/i)).not.toBeInTheDocument();
  });

  it("stops generation, restores the input, and excludes interrupted turns from the next prompt", async () => {
    const fetchMock = vi.fn()
      .mockImplementationOnce((_url, init) => new Promise((_, reject) => {
        init.signal.addEventListener("abort", () => reject(init.signal.reason));
      }))
      .mockResolvedValueOnce(okResponse("done"));
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();
    render(<ChatInterface deployment={deployment} />);
    const composer = screen.getByLabelText("Message");
    await user.type(composer, "hello{Enter}");
    await user.click(await screen.findByRole("button", { name: "Stop" }));
    expect(composer).toHaveValue("hello");
    expect(loadChat("dep-1")).toEqual([]);
    await user.type(composer, " again{Enter}");
    expect(await screen.findByText("done")).toBeInTheDocument();
    expect(lastRequestBody(fetchMock).messages).toEqual([{ role: "user", content: "hello again" }]);
  });

  it("sends a message and renders the markdown answer with collapsed thinking", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okResponse("<think>let me reason</think>The **answer** is 42"));
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();

    render(<ChatInterface deployment={deployment} />);
    await user.type(screen.getByPlaceholderText(/type your message/i), "what is it?");
    await user.click(screen.getByRole("button", { name: /send/i }));

    await waitFor(() => expect(screen.getByText("answer")).toBeInTheDocument());
    expect(screen.getByText("what is it?")).toBeInTheDocument();
    const thinkToggle = screen.getByRole("button", { name: /thinking/i });
    expect(thinkToggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("let me reason")).not.toBeInTheDocument();
    expect(screen.getByText("12 tokens")).toBeInTheDocument();
    await waitFor(() => expect(loadChat("dep-1")).toHaveLength(2));
  });

  it("strips <think> from prior assistant turns when sending follow-up history", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(okResponse("<think>secret</think>The answer is 42"))
      .mockResolvedValueOnce(okResponse("follow up reply"));
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();

    render(<ChatInterface deployment={deployment} />);
    await user.type(screen.getByPlaceholderText(/type your message/i), "q1");
    await user.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => expect(screen.getByText("The answer is 42")).toBeInTheDocument());

    await user.type(screen.getByPlaceholderText(/type your message/i), "q2");
    await user.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));

    const body = lastRequestBody(fetchMock);
    const assistantTurn = body.messages.find((m: { role: string }) => m.role === "assistant");
    expect(assistantTurn.content).toBe("The answer is 42"); // no <think> re-sent
    expect(assistantTurn.content).not.toContain("<think>");
  });

  it("prepends a system prompt to the request when one is set", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okResponse("ok"));
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();

    render(<ChatInterface deployment={deployment} />);
    await user.click(screen.getByRole("button", { name: /system prompt/i }));
    await user.type(screen.getByPlaceholderText(/optional system prompt/i), "be terse");
    await user.type(screen.getByPlaceholderText(/type your message/i), "hi");
    await user.click(screen.getByRole("button", { name: /send/i }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const body = lastRequestBody(fetchMock);
    expect(body.messages[0]).toEqual({ role: "system", content: "be terse" });
  });

  it("surfaces an API error and keeps a failed prompt editable without persisting it", async () => {
    const { toast } = await import("sonner");
    const toastErr = vi.spyOn(toast, "error").mockImplementation(() => "id");
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 500,
      json: async () => ({ detail: "boom" }),
    } as Response);
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();

    render(<ChatInterface deployment={deployment} />);
    await user.type(screen.getByPlaceholderText(/type your message/i), "hi");
    await user.click(screen.getByRole("button", { name: /send/i }));

    await waitFor(() => expect(toastErr).toHaveBeenCalledWith("boom"));
    expect(screen.getByLabelText("Message")).toHaveValue("hi");
    expect(loadChat("dep-1")).toEqual([]);
  });

  it("uses a separate reasoning_content field and omits the token count when usage is absent", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ choices: [{ message: { content: "the answer", reasoning_content: "deep thought" } }] }),
    } as Response);
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();

    render(<ChatInterface deployment={deployment} />);
    await user.type(screen.getByPlaceholderText(/type your message/i), "hi");
    await user.click(screen.getByRole("button", { name: /send/i }));

    await waitFor(() => expect(screen.getByText("the answer")).toBeInTheDocument());
    expect(screen.getByRole("button", { name: /thinking/i })).toBeInTheDocument(); // reasoning surfaced
    expect(screen.queryByText(/tokens?$/)).not.toBeInTheDocument(); // no usage → no token footer
  });

  it("shows the placeholder when the API returns an empty message", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ choices: [{ message: {} }] }),
    } as Response);
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();

    render(<ChatInterface deployment={deployment} />);
    await user.type(screen.getByPlaceholderText(/type your message/i), "hi");
    await user.click(screen.getByRole("button", { name: /send/i }));

    await waitFor(() => expect(screen.getByText("No response generated")).toBeInTheDocument());
  });

  it("falls back to a generic API error when the error body is unparseable", async () => {
    const { toast } = await import("sonner");
    const toastErr = vi.spyOn(toast, "error").mockImplementation(() => "id");
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 503,
      json: async () => {
        throw new Error("no body");
      },
    } as unknown as Response);
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();

    render(<ChatInterface deployment={deployment} />);
    await user.type(screen.getByPlaceholderText(/type your message/i), "hi");
    await user.click(screen.getByRole("button", { name: /send/i }));

    await waitFor(() => expect(toastErr).toHaveBeenCalledWith("API Error: 503"));
  });

  it("copies the assistant answer (think-stripped) to the clipboard", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okResponse("<think>x</think>just the answer"));
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();
    render(<ChatInterface deployment={deployment} />);
    await user.type(screen.getByPlaceholderText(/type your message/i), "hi");
    await user.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => expect(screen.getByText("just the answer")).toBeInTheDocument());

    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    // Both the user and assistant bubbles have a copy button — the assistant's
    // is the last one.
    const copyButtons = screen.getAllByRole("button", { name: /copy message/i });
    await user.click(copyButtons[copyButtons.length - 1]);
    expect(writeText).toHaveBeenCalledWith("just the answer");
  });

  it("Clear button wipes the conversation after a two-step confirm", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okResponse("hello there"));
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();

    render(<ChatInterface deployment={deployment} />);
    await user.type(screen.getByPlaceholderText(/type your message/i), "hi");
    await user.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => expect(screen.getByText("hello there")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: /^clear$/i }));
    await user.click(screen.getByRole("button", { name: /confirm/i }));

    expect(screen.queryByText("hello there")).not.toBeInTheDocument();
    expect(loadChat("dep-1")).toEqual([]);
  });

  it("reverts the Clear confirm after the timeout if not confirmed", () => {
    vi.useFakeTimers();
    // Seed a stored thread so Clear is enabled on mount (no async send needed).
    saveChat("dep-1", [{ id: "a", role: "user", content: "seed", timestamp: new Date(0) }]);
    render(<ChatInterface deployment={deployment} />);

    fireEvent.click(screen.getByRole("button", { name: /^clear$/i }));
    expect(screen.getByRole("button", { name: /confirm/i })).toBeInTheDocument();

    act(() => vi.advanceTimersByTime(3100));
    expect(screen.getByRole("button", { name: /^clear$/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /confirm/i })).not.toBeInTheDocument();
    // The conversation was NOT cleared (only armed then timed out).
    expect(loadChat("dep-1")).toHaveLength(1);
  });

  it("restores a stored conversation on remount", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okResponse("persisted reply"));
    vi.stubGlobal("fetch", fetchMock);
    const user = userEvent.setup();

    const { unmount } = render(<ChatInterface deployment={deployment} />);
    await user.type(screen.getByPlaceholderText(/type your message/i), "remember me");
    await user.click(screen.getByRole("button", { name: /send/i }));
    await waitFor(() => expect(screen.getByText("persisted reply")).toBeInTheDocument());
    unmount();

    render(<ChatInterface deployment={deployment} />);
    expect(screen.getByText("remember me")).toBeInTheDocument();
    expect(screen.getByText("persisted reply")).toBeInTheDocument();
  });
});

describe("Chat files", () => {
  const chat = { ...deployment, model_type: "inference", engine: "vllm" };

  it.each([
    ["image/png", { type: "image_url", image_url: { url: "data:image/png;base64,eA==" } }],
    ["image/jpeg", { type: "image_url", image_url: { url: "data:image/jpeg;base64,eA==" } }],
    ["audio/x-wav", { type: "input_audio", input_audio: { format: "wav", data: "eA==" } }],
    ["video/mp4", { type: "video_url", video_url: { url: "data:video/mp4;base64,eA==" } }],
  ] as const)("sends %s once, without storing or replaying the exchange", async (type, part) => {
    const request = vi.fn().mockResolvedValueOnce(okResponse("Private answer")).mockResolvedValueOnce(okResponse("Next answer"));
    vi.stubGlobal("fetch", request);
    saveChat("dep-1", [{ id: "a", role: "user", content: "Earlier question", timestamp: new Date() }]);
    render(<ChatInterface deployment={chat} />);
    const input = screen.getByLabelText("Message");
    const file = new File(["x"], "private-name", { type });
    fireEvent.change(screen.getByLabelText("Chat attachment"), { target: { files: [file] } });
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    expect(screen.getByText("private-name")).toBeInTheDocument();
    fireEvent.change(input, { target: { value: "Private question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("Private answer")).toBeInTheDocument();
    await screen.findByRole("button", { name: "Send" });
    expect(request.mock.calls[0][0]).toMatch(/\/v1\/chat\/completions$/);
    expect(request.mock.calls[0][1]).toMatchObject({ redirect: "error", cache: "no-store" });
    expect(lastRequestBody(request).messages).toEqual([
      { role: "user", content: [{ type: "text", text: "Private question" }, part] },
    ]);
    expect(screen.queryByText("private-name")).toBeNull();
    expect(JSON.stringify(sessionStorage)).not.toMatch(/eA==|private/i);
    fireEvent.change(input, { target: { value: "Next question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await screen.findByText("Next answer");
    expect(lastRequestBody(request).messages).toEqual([
      { role: "user", content: "Earlier question" }, { role: "user", content: "Next question" },
    ]);
    expect(screen.queryByText("Private answer")).toBeNull();
    // A streamed draft can appear before the completed turn is persisted.
    await waitFor(() => expect(loadChat("dep-1").map(m => m.content))
      .toEqual(["Earlier question", "Next question", "Next answer"]));
  });

  it("rejects unsupported uploads, lets the user remove a file and hides controls for incompatible engines", () => {
    const request = vi.fn();
    vi.stubGlobal("fetch", request);
    const { rerender } = render(<ChatInterface deployment={chat} />);
    const choose = (file: File) => fireEvent.change(screen.getByLabelText("Chat attachment"), { target: { files: [file] } });
    choose(new File(["x"], "test.svg", { type: "image/svg+xml" }));
    expect(screen.getByRole("alert")).toHaveTextContent("PNG, JPEG, WAV or MP4");
    const file = new File(["x"], "test.mp4", { type: "video/mp4" });
    Object.defineProperty(file, "size", { value: 16 * 1024 * 1024 + 1 });
    choose(file);
    expect(screen.getByRole("alert")).toHaveTextContent("16 MiB");
    choose(new File(["x"], "photo", { type: "image/png" }));
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Remove file" }));
    expect(screen.queryByText("photo")).toBeNull();
    rerender(<ChatInterface deployment={{ ...chat, engine: "ollama" }} />);
    expect(screen.queryByRole("button", { name: "Attach" })).toBeNull();
    expect(request).not.toHaveBeenCalled();
  });

  it("aborts in-flight requests without saving the file or question", async () => {
    const request = vi.fn((_: string, init: RequestInit) => new Promise((_, reject) => {
      init.signal?.addEventListener("abort", () => reject(init.signal?.reason));
    }));
    vi.stubGlobal("fetch", request);
    render(<ChatInterface deployment={chat} />);
    fireEvent.change(screen.getByLabelText("Chat attachment"), { target: { files: [new File(["x"], "photo", { type: "image/png" })] } });
    fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Private question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(request).toHaveBeenCalledOnce());
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(screen.getByLabelText("Message")).toHaveValue("Private question"));
    expect(request.mock.calls[0][1].signal?.aborted).toBe(true);
    expect(screen.queryByText("photo")).toBeNull();
    expect(loadChat("dep-1")).toEqual([]);
  });
});

describe("ChatMessageItem", () => {
  const base = (over: Partial<ChatMessage>): ChatMessage => ({
    id: "m",
    role: "assistant",
    content: "",
    timestamp: new Date("2026-06-12T00:00:00.000Z"),
    ...over,
  });

  it("renders a thinking-only turn without an empty answer bubble or footer", () => {
    render(<ChatMessageItem message={base({ content: "<think>just reasoning</think>" })} />);
    expect(screen.getByRole("button", { name: /thinking/i })).toBeInTheDocument();
    expect(screen.queryByText("No response generated")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /copy message/i })).not.toBeInTheDocument();
  });

  it("shows a placeholder when the assistant returned nothing at all", () => {
    render(<ChatMessageItem message={base({ content: "" })} />);
    expect(screen.getByText("No response generated")).toBeInTheDocument();
  });

  it("does not mislabel a reasoning-only response as 'No response generated'", () => {
    render(<ChatMessageItem message={base({ content: "", reasoning: "thought hard" })} />);
    expect(screen.queryByText("No response generated")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /thinking/i })).toBeInTheDocument();
  });

  it("renders a user message as plain text", () => {
    render(<ChatMessageItem message={base({ role: "user", content: "hi there" })} />);
    expect(screen.getByText("hi there")).toBeInTheDocument();
  });

  it("resets the copied indicator after the timeout", async () => {
    vi.useFakeTimers();
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
      configurable: true,
    });
    const { container } = render(<ChatMessageItem message={base({ content: "hello answer" })} />);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /copy message/i }));
    });
    expect(container.querySelector(".lucide-check")).not.toBeNull();
    act(() => vi.advanceTimersByTime(2100));
    expect(container.querySelector(".lucide-check")).toBeNull();
  });

  it("reports a blocked clipboard without showing a success indicator", async () => {
    const { toast } = await import("sonner");
    const toastErr = vi.spyOn(toast, "error").mockImplementation(() => "id");
    const user = userEvent.setup();
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: vi.fn().mockRejectedValue(new Error("disabled")) },
      configurable: true,
    });
    const { container } = render(<ChatMessageItem message={base({ content: "answer" })} />);
    await user.click(screen.getByRole("button", { name: /copy message/i }));
    expect(toastErr).toHaveBeenCalledWith(expect.stringContaining("Could not copy"));
    expect(container.querySelector(".lucide-check")).toBeNull();
  });

  it("copy falls back to raw content for a placeholder (no answer) turn", () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    render(<ChatMessageItem message={base({ content: "" })} />);
    fireEvent.click(screen.getByRole("button", { name: /copy message/i }));
    expect(writeText).toHaveBeenCalledWith("");
  });
});
