interface Completion {
  content: string;
  reasoning?: string;
  tokens?: number;
}

// Both text endpoints accept JSON and OpenAI-compatible SSE. A network chunk
// may end midway through a Unicode character or a data line.
export async function readCompletion(response: Response, onText: (text: string) => void): Promise<Completion> {
  if (!response.headers?.get("content-type")?.includes("text/event-stream")) {
    const data = await response.json();
    const choice = data.choices?.[0];
    return {
      content: choice?.message?.content ?? choice?.text ?? "",
      reasoning: choice?.message?.reasoning_content ?? choice?.message?.reasoning,
      tokens: data.usage?.completion_tokens,
    };
  }
  if (!response.body) throw new Error("The model returned an empty stream.");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  const output: Completion = { content: "" };
  let pending = "";
  let finished = false;
  try {
    while (true) {
      const { done, value } = await reader.read();
      pending += decoder.decode(value, { stream: !done });
      const lines = pending.split("\n");
      pending = done ? "" : lines.pop() ?? "";
      for (const line of lines) {
        if (!line.startsWith("data:")) continue;
        const payload = line.slice(5).trim();
        if (!payload) continue;
        if (payload === "[DONE]") return output;
        const data = JSON.parse(payload);
        if (data.error) throw new Error(data.error.message || "The model stopped responding.");
        const choice = data.choices?.[0];
        const text = choice?.delta?.content ?? choice?.text;
        const reasoning = choice?.delta?.reasoning_content ?? choice?.delta?.reasoning;
        if (reasoning) output.reasoning = (output.reasoning ?? "") + reasoning;
        if (choice?.finish_reason) finished = true;
        if (typeof data.usage?.completion_tokens === "number") output.tokens = data.usage.completion_tokens;
        if (text) {
          output.content += text;
          onText(output.content);
        }
      }
      if (done) break;
    }
    if (!finished) throw new Error("The response stream ended early.");
    return output;
  } finally {
    await reader.cancel().catch(() => undefined);
  }
}
