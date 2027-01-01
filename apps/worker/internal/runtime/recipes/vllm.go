package recipes

import (
	"fmt"
	"regexp"
	"strconv"
	"strings"

	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/config/vllm"
)

var precisionName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]*$`)
var hfCommit = regexp.MustCompile(`^[0-9a-f]{40}$`)

// The controller sends JSON numbers as float64 and may pass a checkpoint's
// context limit separately from the operator's requested context length.
func prepareVLLMConfig(cfg map[string]any) error {
	for _, key := range []string{"dtype", "quantization", "kv_cache_dtype"} {
		value, ok := cfg[key]
		if !ok {
			continue
		}
		if value == "" || value == "auto" {
			delete(cfg, key)
			continue
		}
		name, ok := value.(string)
		if !ok || !precisionName.MatchString(name) {
			return fmt.Errorf("%s must be a precision or quantization name", key)
		}
		if key == "kv_cache_dtype" && name == "int8" {
			return fmt.Errorf("kv_cache_dtype int8 is unsupported by the pinned vLLM image")
		}
	}

	for _, key := range []string{"max_model_len", "native_max_model_len", "max_num_batched_tokens"} {
		if value, ok := cfg[key]; ok {
			number, err := strconv.Atoi(cliArg(value))
			if err != nil || number <= 0 {
				return fmt.Errorf("%s must be a positive integer", key)
			}
			cfg[key] = number
		}
	}
	if native, ok := cfg["native_max_model_len"].(int); ok {
		if requested, ok := cfg["max_model_len"].(int); !ok || native < requested {
			cfg["max_model_len"] = native
		}
	}
	if _, ok := cfg["enable_prefix_caching"].(bool); !ok {
		return fmt.Errorf("enable_prefix_caching must be a boolean")
	}
	return nil
}

// vllmRecipe builds an invocation of vllm/vllm-openai.
type vllmRecipe struct {
	image        string
	port         int
	readyPath    string
	drainSeconds int
}

func (r vllmRecipe) BuildPlan(in BuildInput) (Plan, error) {
	if err := validate(in); err != nil {
		return Plan{}, err
	}
	// vLLM is GPU-only: enforce at least one index after shared validation.
	if err := requireGPU(in); err != nil {
		return Plan{}, err
	}
	model := stripScheme(in.ArtifactURI)
	// Check before scalar sanitization. Dropping a malformed pin would start
	// the default branch under a deployment ID approved for a specific commit.
	if raw, present := in.Config["revision"]; present {
		commit, ok := raw.(string)
		if !ok || !hfCommit.MatchString(commit) || !strings.HasPrefix(in.ArtifactURI, "hf://") {
			return Plan{}, fmt.Errorf("revision requires an hf:// artifact and a 40-character lowercase hexadecimal commit")
		}
	}
	cfg := sanitiseConfig(in.Config)

	// ----- GPU-aware default flags -----
	envDefaults := map[string]string{
		"CUDA_MODULE_LOADING": "LAZY",
	}
	gpuCfg, gpuEnv := vllm.GPUOptimalConfig(in.GPUName, in.GPUMemoryMiB, len(in.GPUIndices))
	task, _ := cfg["model_type"].(string)
	pooling := task == "embedding" || task == "rerank"
	if pooling || task == "audio_generation" {
		// Chat profile sizes can exceed the model's encoder limits. Keep
		// hardware settings and explicit limits, and let vLLM infer the rest.
		delete(gpuCfg, "max_model_len")
		delete(gpuCfg, "max_num_seqs")
		delete(gpuCfg, "max_num_batched_tokens")
		gpuCfg["enable_prefix_caching"] = false
		if cfg["enable_prefix_caching"] == true {
			return Plan{}, fmt.Errorf("prefix caching requires a generative chat recipe")
		}
	}
	for k, v := range gpuCfg {
		if _, ok := cfg[k]; !ok {
			cfg[k] = v
		}
	}
	if err := prepareVLLMConfig(cfg); err != nil {
		return Plan{}, err
	}
	for k, v := range gpuEnv {
		envDefaults[k] = v
	}
	// LD_LIBRARY_PATH is set after gpuEnv so GPU profiles cannot accidentally
	// override it. This path fixes an AWS DLAMI driver mismatch (see below)
	// that would otherwise leave deploys stuck in DEPLOYING.
	//
	// The vllm-openai image bakes a CUDA forward-compat driver (e.g.
	// /usr/local/cuda/compat/libcuda.so.575) ahead of the standard lib dirs
	// in its ld.so cache. CUDA forward-compat is meant to let a newer CUDA
	// userspace run on an OLDER kernel driver. On hosts whose NVIDIA driver
	// is NEWER than that compat lib (e.g. AWS DLAMI driver 580), the loader
	// still binds the compat libcuda — now mismatched against the running
	// kernel module — and CUDA init dies with "Error 803: system has
	// unsupported display driver / cuda driver combination" before a single
	// weight is fetched, leaving the deploy stuck DEPLOYING. Putting the
	// multiarch dir (where the nvidia-container-toolkit injects the HOST
	// driver's libcuda, which always matches the running kernel module)
	// FIRST on LD_LIBRARY_PATH makes the container bind the correct driver
	// and bypass the broken compat shim. The remaining dirs preserve the
	// image's own search path for the rest of the CUDA toolkit.
	envDefaults["LD_LIBRARY_PATH"] = "/usr/lib/x86_64-linux-gnu:/usr/local/nvidia/lib64:/usr/local/cuda/lib64"

	cmd := []string{
		model,
		"--served-model-name", model,
		"--host", "0.0.0.0",
		"--port", fmt.Sprintf("%d", r.port),
	}
	if pooling {
		cmd = append(cmd, "--runner", "pooling")
	}
	// vLLM 0.22.1 aborts active requests by default. Allow extra time for
	// process teardown before Docker can send SIGKILL.
	stopSeconds := 0
	if r.drainSeconds > 0 {
		cmd = append(cmd, "--shutdown-timeout", strconv.Itoa(r.drainSeconds))
		stopSeconds = r.drainSeconds + 15
	}
	var pinnedModel string
	if commit, ok := cfg["revision"].(string); ok {
		pinnedModel = in.ArtifactURI + "@" + commit
		cmd = append(cmd, "--revision", commit, "--tokenizer-revision", commit, "--code-revision", commit)
	}
	// Apply config flags. Use --kebab-case to match vLLM convention.
	for _, k := range []string{
		"tensor_parallel_size", "pipeline_parallel_size",
		"dtype", "max_model_len", "max_num_seqs",
		"gpu_memory_utilization", "quantization",
		"kv_cache_dtype", "max_num_batched_tokens",
	} {
		if v, ok := cfg[k]; ok {
			cmd = append(cmd, dashed(k), cliArg(v))
		}
	}
	if v, ok := cfg["enforce_eager"].(bool); ok && v {
		cmd = append(cmd, "--enforce-eager")
	}
	if cfg["enable_prefix_caching"] == true {
		cmd = append(cmd, "--enable-prefix-caching")
	} else {
		cmd = append(cmd, "--no-enable-prefix-caching")
	}
	if v, ok := cfg["trust_remote_code"].(bool); ok && v {
		cmd = append(cmd, "--trust-remote-code")
	}

	env := mergeEnv(in.Env, envDefaults)

	return Plan{
		Image:              r.image,
		PinnedModel:        pinnedModel,
		ContainerName:      containerName("inferia-vllm", in.DeploymentID),
		Cmd:                cmd,
		Env:                env,
		ContainerPort:      r.port,
		HostPort:           in.HostPort,
		GPUIndices:         in.GPUIndices,
		ReadyPath:          r.readyPath,
		StopTimeoutSeconds: stopSeconds,
	}, nil
}

// The Omni CUDA image has no entrypoint. Its model-specific stages choose
// their own settings. Never apply the chat GPU profile or arbitrary flags.
type omniRecipe struct{}

var omniRepo = regexp.MustCompile(`^hf://([A-Za-z0-9][A-Za-z0-9_.-]*/)?[A-Za-z0-9][A-Za-z0-9_.-]*$`)

func (omniRecipe) BuildPlan(in BuildInput) (Plan, error) {
	if err := validate(in); err != nil {
		return Plan{}, err
	}
	if err := requireGPU(in); err != nil {
		return Plan{}, err
	}
	if !omniRepo.MatchString(in.ArtifactURI) {
		return Plan{}, fmt.Errorf("Omni requires a Hugging Face repository")
	}
	if _, ok := in.Config["revision"]; ok {
		return Plan{}, fmt.Errorf("Omni requires a release recipe, not a model revision")
	}
	switch in.Config["model_type"] {
	case nil, "image_generation", "video_generation", "audio_generation":
	default:
		return Plan{}, fmt.Errorf("unsupported Omni task")
	}
	if in.Config["trust_remote_code"] == true {
		return Plan{}, fmt.Errorf("Omni does not allow remote model code")
	}
	env := make(map[string]string)
	for _, key := range []string{"HF_TOKEN", "HF_ENDPOINT"} {
		if value := in.Env[key]; value != "" {
			env[key] = value
		}
	}
	return Plan{
		ContainerName:    containerName("inferia-vllm", in.DeploymentID),
		Cmd:              []string{"vllm", "serve", stripScheme(in.ArtifactURI), "--omni", "--host", "0.0.0.0", "--port", "8000"},
		Env:              env,
		ContainerPort:    8000,
		HostPort:         in.HostPort,
		GPUIndices:       in.GPUIndices,
		ReadyPath:        "/health",
		ReadinessTimeout: diffusionReadinessTimeout,
	}, nil
}

func mergeEnv(user, defaults map[string]string) map[string]string {
	out := map[string]string{}
	for k, v := range defaults {
		out[k] = v
	}
	for k, v := range user {
		out[k] = v
	}
	return out
}
