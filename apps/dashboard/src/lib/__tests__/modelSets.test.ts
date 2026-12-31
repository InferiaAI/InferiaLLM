import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Deployment } from "@/hooks/useReadyDeployments";
import { getToken } from "@/lib/tokenStore";
import { runModelSet, type Config, type StageResult } from "../modelSets";

vi.mock("@/lib/api", () => ({ INFERENCE_URL: "/inf/" }));
vi.mock("@/lib/tokenStore", () => ({ getToken: vi.fn() }));

const config: Config = {
  name: "", mode: "compare", primary_id: "a", secondary_id: "b",
  transcription_id: null, speech_id: null, instructions: "Be concise.",
  temperature: 0.2, max_tokens: 200, voice: "alloy", timeout_seconds: 5,
};
const voice: Config = { ...config, mode: "voice", secondary_id: null, transcription_id: "c", speech_id: "d" };
const file = new File(["recording"], "note.ogg", { type: "audio/ogg" });
const deployments: Deployment[] = ["a", "b", "c", "d"].map((id, index) => ({
  id, name: id, modelName: "model-" + id, model_type: index > 1 ? "audio_generation" : "inference",
  endpointUrl: "https://external.invalid", status: index % 2 ? "RUNNING" : "READY",
}));
const request = vi.fn<typeof fetch>();
const updates: StageResult[] = [];
const record = (event: StageResult) => updates.push(event);
const states = () => updates.map(event => [event.stage, event.status]);
const payload = (index: number) => JSON.parse(String(request.mock.calls[index][1]?.body));
const answer = (content: string) => Response.json({
  choices: [{ message: { content } }], usage: { completion_tokens: 42 },
});
let controller: AbortController;
beforeEach(() => {
  controller = new AbortController();
  updates.length = 0;
  vi.mocked(getToken).mockReturnValue("session");
  vi.stubGlobal("fetch", request.mockReset());
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("runModelSet", () => {
  it("starts both comparison requests immediately and varies only the model", async () => {
    request.mockResolvedValueOnce(answer("first")).mockResolvedValueOnce(answer("second"));
    const run = runModelSet(config, deployments, " hello ", controller.signal, record);
    expect(states()).toEqual([["primary", "running"], ["secondary", "running"]]);
    expect(request).toHaveBeenCalledTimes(2);
    expect(payload(0)).toEqual({
      model: "model-a", temperature: 0.2, max_tokens: 200, stream: false,
      messages: [{ role: "system", content: "Be concise." }, { role: "user", content: "hello" }],
    });
    expect(payload(1)).toEqual({ ...payload(0), model: "model-b" });
    await run;
    expect(updates).toContainEqual({ stage: "primary", status: "done", ms: expect.any(Number), text: "first", tokens: 42 });
    expect(updates).toContainEqual({ stage: "secondary", status: "done", ms: expect.any(Number), text: "second", tokens: 42 });
  });

  it("uses only the draft answer and original request for review", async () => {
    request.mockResolvedValueOnce(answer("<think>private</think>Draft")).mockResolvedValueOnce(answer("Final"));
    const run = runModelSet({ ...config, mode: "review" }, deployments, "question", controller.signal, record);
    expect(request).toHaveBeenCalledTimes(1);
    await run;
    expect(states()).toEqual([["primary", "running"], ["primary", "done"], ["secondary", "running"], ["secondary", "done"]]);
    expect(payload(1).messages).toEqual([
      ...payload(0).messages, { role: "assistant", content: "Draft" },
      { role: "user", content: expect.stringMatching(/review/i) },
    ]);
    expect(updates.at(-1)?.text).toBe("Final");
  });

  it("sends multipart audio through chat and returns a speech blob from the gateway", async () => {
    request.mockResolvedValueOnce(Response.json({ text: "hello" }))
      .mockResolvedValueOnce(answer("welcome"))
      .mockResolvedValueOnce(new Response("voice bytes", { headers: { "content-type": "audio/mpeg" } }));
    await runModelSet(voice, deployments, file, controller.signal, record);
    expect(request.mock.calls.map(([url]) => url)).toEqual([
      "/inf/v1/audio/transcriptions", "/inf/v1/chat/completions", "/inf/v1/audio/speech",
    ]);
    for (const [, init] of request.mock.calls) {
      expect(init?.method).toBe("POST");
      expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer session");
      expect(new Headers(init?.headers).get("x-sandbox")).toBe("true");
    }
    expect(new Headers(request.mock.calls[0][1]?.headers).has("content-type")).toBe(false);
    const data = request.mock.calls[0][1]?.body as FormData;
    expect(data.get("file")).toBe(file);
    expect(data.get("model")).toBe("model-c");
    expect(payload(1).messages.at(-1)).toEqual({ role: "user", content: "hello" });
    expect(payload(2)).toEqual({ model: "model-d", voice: "alloy", input: "welcome" });
    expect(updates.at(-1)).toMatchObject({ stage: "speech", status: "done", audio: { type: "audio/mpeg", size: 11 } });
  });

  it("preserves the other comparison result and hides server error bodies", async () => {
    request.mockResolvedValueOnce(new Response("sensitive details", { status: 403 })).mockResolvedValueOnce(answer("ok"));
    await expect(runModelSet(config, deployments, "test", controller.signal, record)).rejects.toThrow(/403/);
    expect(updates).toContainEqual(expect.objectContaining({ stage: "secondary", text: "ok" }));
    expect(updates).toContainEqual(expect.objectContaining({ stage: "primary", status: "error" }));
    expect(JSON.stringify(updates)).not.toContain("sensitive details");
  });

  it("stops dependent requests after an empty response", async () => {
    request.mockResolvedValueOnce(answer("<think>only</think>"));
    await expect(runModelSet({ ...config, mode: "review" }, deployments, "q", controller.signal, record)).rejects.toThrow(/no answer/);
    expect(request).toHaveBeenCalledTimes(1);
    expect(states()).toEqual([["primary", "running"], ["primary", "error"]]);
  });

  it.each([
    { secondary_id: "a" }, { primary_id: "c" }, { secondary_id: "missing" },
    { temperature: Number.NaN }, { temperature: -1 }, { temperature: 3 },
    { max_tokens: 0 }, { max_tokens: 4097 }, { max_tokens: 1.2 },
    { timeout_seconds: 4 }, { timeout_seconds: 181 },
    { instructions: "x".repeat(2001) }, { voice: "x".repeat(65) },
  ])("checks configuration before any calls %#", async change => {
    await expect(runModelSet({ ...config, ...change }, deployments, "q", controller.signal, record)).rejects.toThrow();
    expect(request).not.toHaveBeenCalled();
    expect(updates).toEqual([]);
  });

  it("validates the last stage and audio size before uploading", async () => {
    const large = new File(["sample"], "sample.wav", { type: "audio/wav" });
    Object.defineProperty(large, "size", { value: 25 * 1024 * 1024 });
    await expect(runModelSet(voice, deployments, large, controller.signal, record)).rejects.toThrow(/24 MiB/);
    await expect(runModelSet({ ...voice, speech_id: "a" }, deployments, file, controller.signal, record)).rejects.toThrow(/audio/);
    await expect(runModelSet(voice, deployments, "hello", controller.signal, record)).rejects.toThrow(/audio/);
    const offline = deployments.map(d => d.id === "d" ? { ...d, status: "STOPPED" } : d);
    await expect(runModelSet(voice, offline, file, controller.signal, record)).rejects.toThrow(/ready/);
    expect(request).not.toHaveBeenCalled();
  });

  it("does not send a request without a session", async () => {
    vi.mocked(getToken).mockReturnValue(null);
    await expect(runModelSet(config, deployments, "q", controller.signal, record)).rejects.toThrow(/Sign in/);
    expect(request).not.toHaveBeenCalled();
  });

  it("does not forward an oversized answer to the speech endpoint", async () => {
    request.mockResolvedValueOnce(Response.json({ text: "hello" })).mockResolvedValueOnce(answer("x".repeat(4097)));
    await expect(runModelSet(voice, deployments, file, controller.signal, record)).rejects.toThrow(/4,096/);
    expect(request).toHaveBeenCalledTimes(2);
    expect(updates.at(-1)).toMatchObject({ stage: "speech", status: "error" });
  });

  it("blocks late updates and requests when a pending request ignores cancellation", async () => {
    let finish!: (r: Response) => void;
    request.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    const run = runModelSet({ ...config, mode: "review" }, deployments, "q", controller.signal, record);
    controller.abort();
    await expect(run).rejects.toMatchObject({ name: "AbortError" });
    finish(answer("late"));
    await new Promise(resolve => setTimeout(resolve, 0));
    expect(states()).toEqual([["primary", "running"]]);
    expect(request.mock.calls[0][1]?.signal?.aborted).toBe(true);
    expect(request).toHaveBeenCalledTimes(1);
  });

  it("observes cancellation from an update callback before starting another model", async () => {
    request.mockResolvedValueOnce(answer("draft"));
    await expect(runModelSet({ ...config, mode: "review" }, deployments, "q", controller.signal, event => {
      if (event.status === "done") controller.abort();
    })).rejects.toMatchObject({ name: "AbortError" });
    expect(request).toHaveBeenCalledTimes(1);
  });

  it("enforces one timeout across all stages and releases the timer", async () => {
    vi.useFakeTimers();
    request.mockImplementationOnce(() => new Promise(resolve => setTimeout(() => resolve(answer("draft")), 4000)))
      .mockImplementationOnce(() => new Promise(() => {}));
    const run = runModelSet({ ...config, mode: "review" }, deployments, "q", controller.signal, record);
    const error = expect(run).rejects.toThrow(/timed out/);
    await vi.advanceTimersByTimeAsync(5000);
    await error;
    expect(request).toHaveBeenCalledTimes(2);
    expect(updates.at(-1)).toMatchObject({ stage: "secondary", status: "error" });
    expect(vi.getTimerCount()).toBe(0);
  });
});
