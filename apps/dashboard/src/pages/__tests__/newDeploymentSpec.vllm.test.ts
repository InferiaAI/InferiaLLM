import { describe, it, expect } from "vitest";

import { buildVllmSettings } from "../newDeploymentSpec";

describe("buildVllmSettings", () => {
  it("sends what the form says, under the engine's names", () => {
    expect(buildVllmSettings({
      maxModelLen: "8192", gpuUtil: "0.8", dtype: "bfloat16", quantization: "fp8", enforceEager: true,
    })).toEqual({
      max_model_len: 8192, gpu_memory_utilization: 0.8, dtype: "bfloat16", quantization: "fp8", enforce_eager: true,
    });
  });

  it("sends nothing for an untouched form, so the worker picks for the GPU", () => {
    expect(buildVllmSettings({
      maxModelLen: "", gpuUtil: "", dtype: "auto", quantization: "", enforceEager: false,
    })).toEqual({});
  });

  it.each([
    ["maxModelLen", "0"], ["maxModelLen", "-5"], ["maxModelLen", "lots"],
    ["gpuUtil", "0"], ["gpuUtil", "1.5"], ["gpuUtil", "half"],
  ])("leaves out an impossible %s of %s", (field, value) => {
    expect(buildVllmSettings({ [field]: value })).toEqual({});
  });

  it("accepts a GPU util of exactly 1", () => {
    expect(buildVllmSettings({ gpuUtil: "1" })).toEqual({ gpu_memory_utilization: 1 });
  });
});
