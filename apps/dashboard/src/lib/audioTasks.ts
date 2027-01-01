// Worker engines expose one audio operation per model. An attached service
// can expose either route, including both under the same alias.
export type AudioTask = "transcription" | "speech";

export function audioTasks(engine?: string): readonly AudioTask[] {
  switch (engine?.toLowerCase()) {
    case "vllm": return ["transcription"];
    case "vllm-omni":
    case "vllm_omni": return ["speech"];
    default: return ["transcription", "speech"];
  }
}
