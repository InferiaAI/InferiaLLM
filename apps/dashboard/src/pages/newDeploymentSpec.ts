// The vLLM settings saved on a deployment. A blank field, "auto" or an unticked
// box is left out, so the worker's GPU profile or the engine decides it.
export function buildVllmSettings(opts: {
  maxModelLen?: string;
  gpuUtil?: string;
  dtype?: string;
  quantization?: string;
  enforceEager?: boolean;
}): Record<string, string | number | boolean> {
  const settings: Record<string, string | number | boolean> = {};
  const maxModelLen = parseInt(opts.maxModelLen ?? "", 10);
  if (maxModelLen > 0) settings.max_model_len = maxModelLen;
  const gpuUtil = parseFloat(opts.gpuUtil ?? "");
  if (gpuUtil > 0 && gpuUtil <= 1) settings.gpu_memory_utilization = gpuUtil;
  if (opts.dtype && opts.dtype !== "auto") settings.dtype = opts.dtype;
  if (opts.quantization) settings.quantization = opts.quantization;
  if (opts.enforceEager) settings.enforce_eager = true;
  return settings;
}
