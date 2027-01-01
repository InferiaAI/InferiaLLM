import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ReadText, Rerank } from "./DocumentTools";

vi.mock("@/lib/tokenStore", () => ({ getToken: () => "sandbox-token" }));
const request = vi.fn<typeof fetch>();
beforeEach(() => {
  vi.stubGlobal("fetch", request.mockReset());
  sessionStorage.clear();
});
afterEach(() => vi.unstubAllGlobals());

function enter(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}
function choose(file = new File(["x"], "private.png", { type: "image/png" })) {
  fireEvent.change(screen.getByLabelText("Image to read"), { target: { files: [file] } });
}
function submit(name: string) {
  fireEvent.click(screen.getByRole("button", { name }));
}
function payload(path: string) {
  const [url, options] = request.mock.calls[0];
  expect(String(url).endsWith("/v1/" + path)).toBe(true);
  expect(options).toMatchObject({ method: "POST", redirect: "error", cache: "no-store" });
  expect(new Headers(options?.headers).get("x-sandbox")).toBe("true");
  return JSON.parse(String(options?.body));
}

describe("Read text", () => {
  it("uses an inline image, shows plain text with a truncation warning and clears the result on replacement", async () => {
    request.mockResolvedValue(Response.json({ text: "<script>first line</script>\nsecond line", truncated: true }));
    const { container } = render(<ReadText model="visual" />);
    expect(screen.getByRole("button", { name: "Extract text" })).toBeDisabled();
    choose();
    enter("Output limit (tokens)", "256");
    submit("Extract text");
    expect(await screen.findByRole("alert")).toHaveTextContent("stopped early");
    expect(payload("ocr")).toEqual({ model: "visual", image: "data:image/png;base64,eA==", max_tokens: 256 });
    expect(screen.getByText(/first line/)).toHaveTextContent("<script>first line</script>");
    expect(container.querySelector("script")).toBeNull();
    expect(screen.getByRole("img")).toHaveAttribute("src", "data:image/png;base64,eA==");
    expect(sessionStorage.length).toBe(0);
    choose(new File(["y"], "next.jpg", { type: "image/jpeg" }));
    expect(screen.queryByText(/first line/)).toBeNull();
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("rejects unsupported or oversized scans before uploading and cancels an active read", async () => {
    request.mockImplementation((_url, options) => new Promise((_, reject) => {
      options?.signal?.addEventListener("abort", () => reject(options.signal?.reason));
    }));
    render(<ReadText model="visual" />);
    choose(new File(["x"], "test.svg", { type: "image/svg+xml" }));
    expect(screen.getByRole("alert")).toHaveTextContent("PNG or JPEG");
    const file = new File(["x"], "test.png", { type: "image/png" });
    Object.defineProperty(file, "size", { value: 8 * 1024 * 1024 + 1 });
    choose(file);
    expect(screen.getByRole("alert")).toHaveTextContent("8 MiB");
    submit("Extract text");
    expect(request).not.toHaveBeenCalled();
    choose();
    submit("Extract text");
    await waitFor(() => expect(request).toHaveBeenCalledOnce());
    submit("Cancel");
    expect(request.mock.calls[0][1]?.signal?.aborted).toBe(true);
    expect(screen.queryByRole("img")).toBeNull();
  });
});

describe("Document reranking", () => {
  it("preserves input indexes, ignores blank lines, displays negative scores and clears stale results", async () => {
    request.mockResolvedValue(Response.json({ results: [
      { index: 2, relevance_score: 0.72 }, { index: 0, relevance_score: -1.65 },
    ] }));
    render(<Rerank model="search" />);
    enter("Query", " test ");
    enter("Documents", "First\n\nSecond\nThird");
    enter("Results to show", "2");
    submit("Rank documents");
    const rows = await screen.findAllByRole("listitem");
    expect(payload("rerank")).toEqual({ model: "search", query: "test", documents: ["First", "Second", "Third"], top_n: 2 });
    expect(within(rows[0]).getByText("Document 3")).toBeInTheDocument();
    expect(rows[0]).toHaveTextContent("Third");
    expect(rows[1]).toHaveTextContent("-1.65");
    expect(sessionStorage.length).toBe(0);
    enter("Query", "new");
    expect(screen.queryByRole("list")).toBeNull();
  });

  it.each([
    ["x".repeat(8193), "8,192"],
    [Array(101).fill("x").join("\n"), "100 documents"],
    [Array(17).fill("x".repeat(8192)).join("\n"), "131,072"],
  ])("blocks invalid document lengths or counts, case %#", async (input, message) => {
    render(<Rerank model="search" />);
    enter("Query", "find me");
    enter("Documents", input);
    submit("Rank documents");
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(request).not.toHaveBeenCalled();
  });

  it.each([
    [{ index: 1, relevance_score: 0.7 }, { index: 1, relevance_score: 0.1 }],
    [{ index: 0, relevance_score: "unknown" }, { index: 1, relevance_score: 1 }],
    [{ index: 2, relevance_score: 0.8 }, { index: 0, relevance_score: 0.2 }],
  ])("rejects invalid scores, repeated or out-of-range indexes, case %#", async (first, second) => {
    request.mockResolvedValue(Response.json({ results: [first, second] }));
    render(<Rerank model="search" />);
    enter("Query", "test");
    enter("Documents", "first\nsecond");
    submit("Rank documents");
    expect(await screen.findByRole("alert")).toHaveTextContent("invalid document ranking");
    expect(screen.queryByRole("list")).toBeNull();
  });
});
