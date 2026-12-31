// Package vllm provides GPU-aware capacity defaults. Model metadata and
// explicit deployment settings determine weight and cache precision.
//
// GPU identification data (name, VRAM) is expected from the caller — typically
// telemetry.ReadGPU() wired through main.go → dispatcher → BuildInput — so
// this package has no I/O dependency on nvidia-smi.
package vllm

import (
	"strconv"
	"strings"
)

// GPUProfile describes a detected GPU on the host.
type GPUProfile struct {
	Name      string
	MemoryMiB uint64
	SMVersion int
}

// sizing holds the per-GPU scaling parameters for a given GPU count.
// max_num_batched_tokens is capped at 16384 across all profiles — larger
// values statically reserve activation memory and cannibalise KV cache space.
type sizing struct {
	gmu float64
	mml int
	mns int
	mbt int
}

// ---------------------------------------------------------------------------
// SM lookup table
// ---------------------------------------------------------------------------

var smTable = map[string]int{
	"Tesla T4":     75,
	"Tesla V100":   70,
	"NVIDIA A10G":  86,
	"NVIDIA L4":    89,
	"NVIDIA L40S":  89,
	"NVIDIA A100":  80,
	"NVIDIA H100":  90,
	"NVIDIA H200":  90,
	"NVIDIA GH200": 90,
}

// Match the complete family token, allowing board suffixes such as
// "A100-SXM4-80GB". L4, L40 and L40S must not inherit one another's sizing.
func gpuFamily(name string) string {
	fields := strings.Fields(name)
	if len(fields) < 2 {
		return ""
	}
	model, _, _ := strings.Cut(fields[1], "-")
	return fields[0] + " " + model
}

// SMForGPU returns the compute capability for known GPUs, or zero.
func SMForGPU(name string) int {
	return smTable[gpuFamily(name)]
}

// sizingTable maps (GPU prefix, numGPUs) → sizing. Key "prefix" alone is the
// single-GPU default. Key "prefix:N" overrides for exactly N GPUs.
//
// max_num_batched_tokens (mbt) is capped at 16384 to avoid wasting GPU memory
// on activation pre-allocation. See vLLM issue #2492 and
// docs.vllm.ai/configuration/optimization for details.
var sizingTable = map[string]sizing{
	// --- single GPU ---
	"Tesla T4":     {gmu: 0.92, mml: 4096, mns: 16, mbt: 4096},
	"Tesla V100":   {gmu: 0.90, mml: 3072, mns: 12, mbt: 3072},
	"NVIDIA A10G":  {gmu: 0.90, mml: 8192, mns: 32, mbt: 8192},
	"NVIDIA L4":    {gmu: 0.92, mml: 12288, mns: 48, mbt: 12288},
	"NVIDIA L40S":  {gmu: 0.90, mml: 16384, mns: 64, mbt: 16384},
	"NVIDIA A100":  {gmu: 0.92, mml: 8192, mns: 32, mbt: 8192},
	"NVIDIA H100":  {gmu: 0.95, mml: 65536, mns: 512, mbt: 16384},
	"NVIDIA H200":  {gmu: 0.93, mml: 65536, mns: 512, mbt: 16384},
	"NVIDIA GH200": {gmu: 0.93, mml: 65536, mns: 512, mbt: 16384},

	// --- multi-GPU overrides (key = "prefix:N") ---
	"NVIDIA A10G:4": {gmu: 0.90, mml: 8192, mns: 64, mbt: 16384},
	"NVIDIA A10G:8": {gmu: 0.88, mml: 16384, mns: 128, mbt: 16384},
	"NVIDIA L4:4":   {gmu: 0.92, mml: 12288, mns: 64, mbt: 16384},
	"NVIDIA A100:8": {gmu: 0.92, mml: 16384, mns: 128, mbt: 16384},
	"NVIDIA H100:8": {gmu: 0.95, mml: 65536, mns: 512, mbt: 16384},
	"NVIDIA H200:8": {gmu: 0.93, mml: 65536, mns: 512, mbt: 16384},
}

// A100 VRAM-aware sizing overrides (keyed on "prefix:numGPUs:vramMiB").
// Prefix must match the full family key, e.g. "NVIDIA A100".
// A100-PCIe-40GB vs A100-SXM4-80GB have very different capacities.
var sizingByVRAM = map[string]sizing{
	"NVIDIA A100:8:40960": {gmu: 0.92, mml: 16384, mns: 128, mbt: 16384},
	"NVIDIA A100:8:81920": {gmu: 0.92, mml: 32768, mns: 256, mbt: 16384},
	"NVIDIA A100:1:40960": {gmu: 0.92, mml: 16384, mns: 64, mbt: 16384},
	"NVIDIA A100:1:81920": {gmu: 0.92, mml: 32768, mns: 128, mbt: 16384},
}

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

// GPUOptimalConfig returns the recommended vLLM config and env vars for the
// given GPU name, VRAM, and GPU count. The caller is expected to layer user
// config overrides on top (user values win).
//
// When name is empty or the GPU is unknown a safe fallback is returned.
func GPUOptimalConfig(name string, memoryMiB uint64, numGPUs int) (cfg map[string]any, env map[string]string) {
	cfg = map[string]any{}
	// Leave attention backend and precision selection to the pinned engine.
	// GPU capability alone says nothing about a checkpoint's quantization.
	env = map[string]string{}
	family := gpuFamily(name)
	gpu := GPUProfile{Name: family, MemoryMiB: memoryMiB, SMVersion: smTable[family]}
	if gpu.SMVersion == 70 || gpu.SMVersion == 75 {
		cfg["enforce_eager"] = true
	}

	s := lookupSizing(gpu, numGPUs)
	cfg["gpu_memory_utilization"] = s.gmu
	cfg["max_model_len"] = s.mml
	cfg["max_num_seqs"] = s.mns
	cfg["max_num_batched_tokens"] = s.mbt

	cfg["enable_prefix_caching"] = true

	if numGPUs > 1 {
		cfg["tensor_parallel_size"] = numGPUs
	}

	return cfg, env
}

// ---------------------------------------------------------------------------
// internal helpers
// ---------------------------------------------------------------------------

func lookupSizing(gpu GPUProfile, numGPUs int) sizing {
	prefix := gpu.Name
	vram := gpu.MemoryMiB

	// VRAM-specific match by prefix (e.g. A100:1:40960).
	if vram > 0 {
		key := prefix + ":" + strconv.Itoa(numGPUs) + ":" + strconv.FormatUint(vram, 10)
		if s, ok := sizingByVRAM[key]; ok {
			return s
		}
	}

	// Multi-GPU override (e.g. A10G:4).
	if numGPUs > 1 {
		key := prefix + ":" + strconv.Itoa(numGPUs)
		if s, ok := sizingTable[key]; ok {
			return s
		}
	}

	// Single-GPU default.
	if s, ok := sizingTable[prefix]; ok {
		return s
	}

	return sizing{gmu: 0.90, mml: 4096, mns: 32, mbt: 8192}
}
