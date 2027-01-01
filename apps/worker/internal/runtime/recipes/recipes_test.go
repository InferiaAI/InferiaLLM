package recipes

import (
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/distribution/reference"
)

const testEngine = "mirror.example:5000/models/engine@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"

func TestSiteEngineSelection(t *testing.T) {
	t.Setenv("INFERIA_IMAGE_INFERIA_DIFFUSION", "")
	if _, err := Get("inferia-diffusion"); err == nil {
		t.Fatal("legacy engine should require an explicit image")
	}
	for _, bad := range []string{"mirror.example/engine:latest", "mirror.example/model@sha256:abc", "https://user:secret@mirror.example/model"} {
		t.Setenv("INFERIA_IMAGE_VLLM", bad)
		if _, err := Get("vllm"); err == nil || strings.Contains(err.Error(), "secret") {
			t.Fatal("expected safe validation error")
		}
	}
	t.Setenv("INFERIA_IMAGE_VLLM", testEngine)
	recipe, err := Get("vllm")
	if err != nil {
		t.Fatal(err)
	}
	plan, err := recipe.BuildPlan(BuildInput{DeploymentID: "d", ArtifactURI: "hf://org/model", GPUIndices: []int{0}, HostPort: 18000, Config: map[string]any{"image": "other:latest"}})
	if err != nil || plan.Image != testEngine {
		t.Fatalf("expected local override, got %q, %v", plan.Image, err)
	}
}

func TestVLLMNonChatTasks(t *testing.T) {
	r, err := Get("vllm")
	if err != nil {
		t.Fatal(err)
	}
	for _, task := range []string{"embedding", "rerank", "audio_generation"} {
		t.Run(task, func(t *testing.T) {
			in := BuildInput{
				DeploymentID: "d", ArtifactURI: "hf://org/model", GPUIndices: []int{0},
				HostPort: 18000, Config: map[string]any{"model_type": task},
			}
			plan, err := r.BuildPlan(in)
			if err != nil {
				t.Fatal(err)
			}
			for _, flag := range []string{"--max-model-len", "--max-num-seqs", "--max-num-batched-tokens", "--enable-prefix-caching"} {
				if slices.Contains(plan.Cmd, flag) {
					t.Errorf("chat flag %s in %v", flag, plan.Cmd)
				}
			}
			if !slices.Contains(plan.Cmd, "--no-enable-prefix-caching") ||
				strings.Contains(strings.Join(plan.Cmd, " "), "--runner pooling") != (task != "audio_generation") {
				t.Errorf("wrong runner or caching in %v", plan.Cmd)
			}
			in.Config["max_model_len"] = 512
			plan, err = r.BuildPlan(in)
			if err != nil || !strings.Contains(strings.Join(plan.Cmd, " "), "--max-model-len 512") {
				t.Errorf("explicit limit lost: %v, %v", plan.Cmd, err)
			}
			in.Config["enable_prefix_caching"] = true
			if _, err := r.BuildPlan(in); err == nil {
				t.Error("expected incompatible prefix caching to fail")
			}
		})
	}
}

func TestOmniRequiresSiteImageAndUsesOmniCLI(t *testing.T) {
	for _, image := range []string{"", "mirror.example/omni:latest"} {
		t.Setenv("INFERIA_IMAGE_VLLM_OMNI", image)
		if _, err := Get("vllm-omni"); err == nil || slices.Contains(Names(), "vllm-omni") {
			t.Fatal("Omni requires an immutable site image")
		}
	}
	t.Setenv("INFERIA_IMAGE_VLLM_OMNI", testEngine)
	r, err := Get("vllm-omni")
	if err != nil {
		t.Fatal(err)
	}
	in := BuildInput{
		DeploymentID: "test", ArtifactURI: "hf://org/model", GPUIndices: []int{1}, HostPort: 18000,
		Env: map[string]string{"HF_TOKEN": "token", "HF_ENDPOINT": "https://mirror/hf", "PYTHONPATH": "/tmp"},
	}
	for _, task := range []string{"image_generation", "video_generation", "audio_generation"} {
		in.Config = map[string]any{"model_type": task, "max_model_len": 8192, "image": "other:latest"}
		plan, err := r.BuildPlan(in)
		if err != nil {
			t.Fatal(err)
		}
		if plan.Image != testEngine || plan.ReadyPath != "/health" || plan.ReadinessTimeout != diffusionReadinessTimeout ||
			plan.ContainerPort != 8000 || plan.HostPort != 18000 || !slices.Equal(plan.GPUIndices, in.GPUIndices) ||
			strings.Join(plan.Cmd, " ") != "vllm serve org/model --omni --host 0.0.0.0 --port 8000" {
			t.Fatalf("unexpected Omni plan: %q %v", plan.Image, plan.Cmd)
		}
		if len(plan.Env) != 2 || plan.Env["HF_TOKEN"] != "token" || plan.Env["HF_ENDPOINT"] != in.Env["HF_ENDPOINT"] {
			t.Fatal("expected only mirror credentials")
		}
	}
	for _, cfg := range []map[string]any{
		{"revision": strings.Repeat("a", 40)}, {"trust_remote_code": true}, {"model_type": "embedding"},
	} {
		in.Config = cfg
		if _, err := r.BuildPlan(in); err == nil {
			t.Error("accepted unsupported Omni settings")
		}
	}
	in.Config = nil
	for _, uri := range []string{"s3://bucket/model", "hf://--help", "hf://org/model:tag", "hf://../model"} {
		in.ArtifactURI = uri
		if _, err := r.BuildPlan(in); err == nil {
			t.Errorf("accepted %s", uri)
		}
	}
}

func TestPinnedEngineImages(t *testing.T) {
	for engine, tag := range map[string]string{
		"vllm":     "docker.io/vllm/vllm-openai:v0.22.1",
		"ollama":   "docker.io/ollama/ollama:0.40.26",
		"infinity": "docker.io/michaelf34/infinity:0.0.80",
	} {
		key := "INFERIA_IMAGE_" + strings.ToUpper(engine)
		for _, override := range []string{"", testEngine} {
			t.Setenv(key, override)
			r, err := Get(engine)
			if err != nil {
				t.Fatal(err)
			}
			plan, err := r.BuildPlan(BuildInput{DeploymentID: "d", ArtifactURI: "hf://org/model", GPUIndices: []int{0}, HostPort: 18000})
			if err != nil {
				t.Fatal(err)
			}
			if override != "" {
				if plan.Image != override {
					t.Errorf("%s ignored site image", engine)
				}
			} else if _, err := reference.ParseNamed(plan.Image); err != nil || !strings.HasPrefix(plan.Image, tag+"@sha256:") {
				t.Errorf("expected pinned %s, got %q, %v", tag, plan.Image, err)
			}
		}
	}
}

func TestTritonRequiresSiteRepositoryImage(t *testing.T) {
	for _, image := range []string{"", "registry.example.com/triton:latest"} {
		t.Setenv("INFERIA_IMAGE_TRITON", image)
		if _, err := Get("triton"); err == nil || slices.Contains(Names(), "triton") {
			t.Fatal("Triton requires a pinned site image")
		}
	}
	t.Setenv("INFERIA_IMAGE_TRITON", testEngine)
	r, err := Get("triton")
	if err != nil {
		t.Fatal(err)
	}
	plan, err := r.BuildPlan(BuildInput{DeploymentID: "d", ArtifactURI: "hf://org/model", GPUIndices: []int{0}, HostPort: 18000})
	if err != nil || plan.Image != testEngine || !slices.Contains(plan.Cmd, "--model-repository=/models") {
		t.Fatalf("expected site image with bundled models, got %q %v, %v", plan.Image, plan.Cmd, err)
	}
}

func TestRegistry_KnownRecipes(t *testing.T) {
	t.Setenv("INFERIA_IMAGE_TRITON", testEngine)
	t.Setenv("INFERIA_IMAGE_INFERIA_DIFFUSION", testEngine)
	t.Setenv("INFERIA_IMAGE_VLLM_OMNI", testEngine)
	want := []string{"vllm", "ollama", "vllm-omni", "infinity", "triton", "inferia-diffusion"}
	for _, name := range want {
		if _, err := Get(name); err != nil {
			t.Errorf("Get(%q): %v", name, err)
		}
	}
}

func TestRegistry_UnknownRecipe(t *testing.T) {
	if _, err := Get("nope"); err == nil {
		t.Errorf("expected error for unknown recipe")
	}
	if _, err := Get(""); err == nil {
		t.Errorf("expected error for empty recipe")
	}
}

func TestRegistry_Names_Sorted(t *testing.T) {
	t.Setenv("INFERIA_IMAGE_TRITON", testEngine)
	t.Setenv("INFERIA_IMAGE_INFERIA_DIFFUSION", testEngine)
	t.Setenv("INFERIA_IMAGE_VLLM_OMNI", testEngine)
	names := Names()
	if len(names) != 6 {
		t.Fatalf("got %d names", len(names))
	}
	prev := ""
	for _, n := range names {
		if n < prev {
			t.Errorf("names not sorted: %v", names)
			break
		}
		prev = n
	}
}

// Plan covers the user-controllable inputs that flow into BuildPlan: model URI,
// config map, GPU indices, host bind port, deployment id.

func TestBuildPlan_VLLM_Defaults(t *testing.T) {
	r, _ := Get("vllm")
	plan, err := r.BuildPlan(BuildInput{
		DeploymentID: "dep-1",
		ArtifactURI:  "hf://meta-llama/Llama-3.1-8B-Instruct",
		Config:       nil,
		GPUIndices:   []int{0},
		HostPort:     19000,
	})
	if err != nil {
		t.Fatalf("%v", err)
	}
	if !strings.Contains(plan.Image, "vllm-openai") {
		t.Errorf("image: %q", plan.Image)
	}
	if plan.ContainerPort != 8000 && plan.ContainerPort != 9000 {
		t.Errorf("port: %d", plan.ContainerPort)
	}
	if plan.HostPort != 19000 {
		t.Errorf("HostPort: %d", plan.HostPort)
	}
	if plan.ReadyPath == "" {
		t.Errorf("ReadyPath empty")
	}
	if plan.ContainerName == "" || !strings.Contains(plan.ContainerName, "dep-1") {
		t.Errorf("ContainerName: %q", plan.ContainerName)
	}
	// Model id should appear in the command somewhere (as the model arg).
	joined := strings.Join(plan.Cmd, " ")
	if !strings.Contains(joined, "meta-llama/Llama-3.1-8B-Instruct") {
		t.Errorf("cmd missing model: %v", plan.Cmd)
	}
}

// Regression: the vllm-openai image bakes a CUDA forward-compat libcuda ahead
// of the standard lib dirs, which mismatches a newer host kernel driver and
// makes CUDA init fail with Error 803 before any weights are fetched (deploy
// hangs in DEPLOYING). The recipe must default LD_LIBRARY_PATH so the multiarch
// dir (host driver injected by nvidia-container-toolkit) is searched FIRST.
func TestBuildPlan_VLLM_SetsLDLibraryPathForCudaCompat(t *testing.T) {
	r, _ := Get("vllm")
	plan, err := r.BuildPlan(BuildInput{
		DeploymentID: "dep-ld",
		ArtifactURI:  "hf://Qwen/Qwen3-0.6B",
		GPUIndices:   []int{0},
		HostPort:     19000,
	})
	if err != nil {
		t.Fatalf("%v", err)
	}
	ldp, ok := plan.Env["LD_LIBRARY_PATH"]
	if !ok {
		t.Fatalf("LD_LIBRARY_PATH not set; env=%v", plan.Env)
	}
	// The host-driver multiarch dir MUST come first so it wins over the image's
	// baked compat libcuda.
	if !strings.HasPrefix(ldp, "/usr/lib/x86_64-linux-gnu") {
		t.Errorf("LD_LIBRARY_PATH must start with the multiarch dir, got %q", ldp)
	}
	// The toolkit and cuda lib dirs must remain on the path for the rest of the
	// CUDA userspace.
	for _, want := range []string{"/usr/local/nvidia/lib64", "/usr/local/cuda/lib64"} {
		if !strings.Contains(ldp, want) {
			t.Errorf("LD_LIBRARY_PATH missing %q, got %q", want, ldp)
		}
	}
	// The existing CUDA_MODULE_LOADING default must still be present.
	if plan.Env["CUDA_MODULE_LOADING"] != "LAZY" {
		t.Errorf("CUDA_MODULE_LOADING=%q, want LAZY", plan.Env["CUDA_MODULE_LOADING"])
	}
}

// A deploy that explicitly supplies LD_LIBRARY_PATH (rare, advanced) must be
// able to override the default — mergeEnv applies user env over defaults.
func TestBuildPlan_VLLM_UserLDLibraryPathOverridesDefault(t *testing.T) {
	r, _ := Get("vllm")
	plan, err := r.BuildPlan(BuildInput{
		DeploymentID: "dep-ld2",
		ArtifactURI:  "hf://Qwen/Qwen3-0.6B",
		GPUIndices:   []int{0},
		HostPort:     19000,
		Env:          map[string]string{"LD_LIBRARY_PATH": "/custom/path"},
	})
	if err != nil {
		t.Fatalf("%v", err)
	}
	if plan.Env["LD_LIBRARY_PATH"] != "/custom/path" {
		t.Errorf("user LD_LIBRARY_PATH not honored, got %q", plan.Env["LD_LIBRARY_PATH"])
	}
}

func TestBuildPlan_Ollama_StripsHFScheme(t *testing.T) {
	r, _ := Get("ollama")
	plan, err := r.BuildPlan(BuildInput{
		DeploymentID: "dep-2",
		ArtifactURI:  "hf://llama3",
		GPUIndices:   []int{0},
		HostPort:     11434,
	})
	if err != nil {
		t.Fatalf("%v", err)
	}
	// The model id must appear somewhere (cmd or env) so the runtime layer can
	// pull it after the container is ready, and it must not carry the URI scheme.
	allText := strings.Join(plan.Cmd, " ")
	for k, v := range plan.Env {
		allText += " " + k + "=" + v
	}
	if strings.Contains(allText, "hf://") {
		t.Errorf("scheme leaked into plan: %v / %v", plan.Cmd, plan.Env)
	}
	if !strings.Contains(allText, "llama3") {
		t.Errorf("model id missing from plan: %v / %v", plan.Cmd, plan.Env)
	}
}

// Security: artifact URIs go into docker invocations. We accept only safe
// schemes and reject any control/metacharacters.

func TestBuildPlan_RejectsBadURISchemes(t *testing.T) {
	r, _ := Get("vllm")
	bad := []string{
		"file:///etc/passwd",
		"javascript:alert(1)",
		"data:text/plain,abc",
		"",
		"   ",
		"no-scheme-here",
		"ftp://example.com/model",
	}
	for _, uri := range bad {
		_, err := r.BuildPlan(BuildInput{
			DeploymentID: "d",
			ArtifactURI:  uri,
			GPUIndices:   []int{0},
			HostPort:     1234,
		})
		if err == nil {
			t.Errorf("expected reject for %q", uri)
		}
	}
}

func TestBuildPlan_AcceptsAllowedURISchemes(t *testing.T) {
	r, _ := Get("vllm")
	good := []string{
		"s3://bucket/path",
		"gs://bucket/path",
		"hf://org/model",
		"http://example.com/m",
		"https://example.com/m",
		"oci://registry/image:tag",
	}
	for _, uri := range good {
		if _, err := r.BuildPlan(BuildInput{
			DeploymentID: "d",
			ArtifactURI:  uri,
			GPUIndices:   []int{0},
			HostPort:     1234,
		}); err != nil {
			t.Errorf("expected accept for %q: %v", uri, err)
		}
	}
}

func TestBuildPlan_RejectsURIWithMetachars(t *testing.T) {
	r, _ := Get("vllm")
	for _, uri := range []string{
		"hf://model;rm -rf /",
		"hf://model`whoami`",
		"hf://model$(id)",
		"hf://model\nrm",
		"hf://model|cat",
	} {
		if _, err := r.BuildPlan(BuildInput{
			DeploymentID: "d",
			ArtifactURI:  uri,
			GPUIndices:   []int{0},
			HostPort:     1234,
		}); err == nil {
			t.Errorf("expected reject for %q", uri)
		}
	}
}

func TestBuildPlan_ConfigSanitisation(t *testing.T) {
	r, _ := Get("vllm")
	plan, err := r.BuildPlan(BuildInput{
		DeploymentID: "d",
		ArtifactURI:  "hf://org/m",
		GPUIndices:   []int{0},
		HostPort:     1234,
		Config: map[string]any{
			"tensor_parallel_size":   2,
			"gpu_memory_utilization": 0.9,
			"dtype":                  "bfloat16",
			"max_model_len":          4096,

			// Disallowed: should be silently dropped.
			"arbitrary_key":  "DROP",
			"trust_anything": true,

			// Wrong type for allowed key: should be dropped.
			"max_num_seqs": []int{1, 2, 3},

			// Nested dict for allowed key: dropped.
			"quantization": map[string]string{"k": "v"},
		},
	})
	if err != nil {
		t.Fatalf("%v", err)
	}
	joined := strings.Join(plan.Cmd, " ")
	if strings.Contains(joined, "arbitrary_key") || strings.Contains(joined, "DROP") {
		t.Errorf("disallowed config leaked: %v", plan.Cmd)
	}
	if !strings.Contains(joined, "tensor-parallel-size") && !strings.Contains(joined, "tensor_parallel_size") {
		t.Errorf("allowed config missing: %v", plan.Cmd)
	}
}

func TestBuildPlan_OversizedConfigRejected(t *testing.T) {
	r, _ := Get("vllm")
	cfg := map[string]any{}
	for i := 0; i < 65; i++ {
		cfg["k_"+strings.Repeat("x", i)] = i
	}
	_, err := r.BuildPlan(BuildInput{
		DeploymentID: "d",
		ArtifactURI:  "hf://org/m",
		GPUIndices:   []int{0},
		HostPort:     1234,
		Config:       cfg,
	})
	if err == nil {
		t.Errorf("expected error for >64-key config")
	}
}

func TestBuildPlan_LongKeyRejected(t *testing.T) {
	r, _ := Get("vllm")
	_, err := r.BuildPlan(BuildInput{
		DeploymentID: "d",
		ArtifactURI:  "hf://org/m",
		GPUIndices:   []int{0},
		HostPort:     1234,
		Config:       map[string]any{strings.Repeat("k", 129): 1},
	})
	if err == nil {
		t.Errorf("expected error for >128-byte key")
	}
}

func TestBuildPlan_NoGPUIndices(t *testing.T) {
	r, _ := Get("vllm")
	_, err := r.BuildPlan(BuildInput{
		DeploymentID: "d",
		ArtifactURI:  "hf://org/m",
		GPUIndices:   nil,
		HostPort:     1234,
	})
	if err == nil {
		t.Errorf("vllm expects ≥1 GPU; nil should error")
	}
}

func TestBuildPlan_NegativeGPUIndexRejected(t *testing.T) {
	r, _ := Get("vllm")
	_, err := r.BuildPlan(BuildInput{
		DeploymentID: "d",
		ArtifactURI:  "hf://org/m",
		GPUIndices:   []int{-1},
		HostPort:     1234,
	})
	if err == nil {
		t.Errorf("negative GPU index must reject")
	}
}

func TestBuildPlan_DeploymentIDRequired(t *testing.T) {
	r, _ := Get("vllm")
	if _, err := r.BuildPlan(BuildInput{
		ArtifactURI: "hf://org/m",
		GPUIndices:  []int{0},
		HostPort:    1234,
	}); err == nil {
		t.Errorf("expected error for missing DeploymentID")
	}
}

func TestBuildPlan_AllRecipesProduceValidPlan(t *testing.T) {
	// Each shipped recipe must roundtrip a minimal input without error.
	for _, name := range Names() {
		t.Run(name, func(t *testing.T) {
			r, _ := Get(name)
			plan, err := r.BuildPlan(BuildInput{
				DeploymentID: "d-" + name,
				ArtifactURI:  "hf://org/m",
				GPUIndices:   []int{0},
				HostPort:     20000,
			})
			if err != nil {
				t.Fatalf("%v", err)
			}
			if plan.Image == "" {
				t.Errorf("Image empty")
			}
			if plan.ContainerPort == 0 {
				t.Errorf("ContainerPort == 0")
			}
			if plan.ReadyPath == "" {
				t.Errorf("ReadyPath empty")
			}
			if plan.ContainerName == "" {
				t.Errorf("ContainerName empty")
			}
		})
	}
}

func TestBuildPlan_EnvVarsHonoured(t *testing.T) {
	// HF_TOKEN provided via Env propagates into the container env.
	r, _ := Get("vllm")
	plan, err := r.BuildPlan(BuildInput{
		DeploymentID: "d",
		ArtifactURI:  "hf://org/m",
		GPUIndices:   []int{0},
		HostPort:     1234,
		Env:          map[string]string{"HF_TOKEN": "secret123"},
	})
	if err != nil {
		t.Fatalf("%v", err)
	}
	if plan.Env["HF_TOKEN"] != "secret123" {
		t.Errorf("HF_TOKEN missing from plan env")
	}
}

// CPU-tier instances ship without GPUs. Engines that can run inference on
// CPU (ollama, infinity) must build a valid Plan with GPUIndices == nil;
// GPU-only engines (vllm, triton, diffusion) must still reject.
//
// The plan task originally specified these against a hypothetical
// `Prepare(plan)` API; the actual repo uses per-recipe `BuildPlan(in)`,
// so the test bodies are adapted to the existing surface but the names
// and intent map 1:1 to plan task 28.

func TestPrepareAllowsZeroGPUsForCpuFriendlyEngines(t *testing.T) {
	// ollama is in the CPU-friendly set: must NOT reject zero GPUIndices.
	r, err := Get("ollama")
	if err != nil {
		t.Fatalf("Get(ollama): %v", err)
	}
	plan, err := r.BuildPlan(BuildInput{
		DeploymentID: "d-1",
		ArtifactURI:  "hf://smollm2:135m",
		GPUIndices:   []int{},
		HostPort:     19000,
	})
	if err != nil {
		t.Fatalf("ollama with zero GPU should be allowed; got error: %v", err)
	}
	if plan.Image == "" {
		t.Errorf("expected non-empty image for ollama CPU plan")
	}
	if len(plan.GPUIndices) != 0 {
		t.Errorf("expected empty GPUIndices in plan, got %v", plan.GPUIndices)
	}
}

func TestPrepareRejectsZeroGPUsForGpuOnlyEngines(t *testing.T) {
	t.Setenv("INFERIA_IMAGE_TRITON", testEngine)
	t.Setenv("INFERIA_IMAGE_INFERIA_DIFFUSION", testEngine)
	t.Setenv("INFERIA_IMAGE_VLLM_OMNI", testEngine)
	// vllm is GPU-only: must still reject zero GPUIndices.
	r, err := Get("vllm")
	if err != nil {
		t.Fatalf("Get(vllm): %v", err)
	}
	if _, err := r.BuildPlan(BuildInput{
		DeploymentID: "d-1",
		ArtifactURI:  "hf://Qwen/Qwen3-0.6B",
		GPUIndices:   []int{},
		HostPort:     19000,
	}); err == nil {
		t.Fatal("vllm with zero GPU should be rejected")
	}
	// triton and inferia-diffusion are also GPU-only; check them too so a
	// future refactor that drops requireGPU from any of them is caught here.
	for _, name := range []string{"triton", "inferia-diffusion", "vllm-omni"} {
		r, err := Get(name)
		if err != nil {
			t.Fatalf("Get(%q): %v", name, err)
		}
		if _, err := r.BuildPlan(BuildInput{
			DeploymentID: "d-1",
			ArtifactURI:  "hf://org/model",
			GPUIndices:   []int{},
			HostPort:     19000,
		}); err == nil {
			t.Errorf("%s with zero GPU should be rejected", name)
		}
	}
}

func TestPrepareAllowsZeroGPUsForInfinity(t *testing.T) {
	r, err := Get("infinity")
	if err != nil {
		t.Fatalf("Get(infinity): %v", err)
	}
	plan, err := r.BuildPlan(BuildInput{
		DeploymentID: "d-1",
		ArtifactURI:  "hf://BAAI/bge-small-en-v1.5",
		GPUIndices:   []int{},
		HostPort:     19000,
	})
	if err != nil {
		t.Fatalf("infinity with zero GPU should be allowed; got error: %v", err)
	}
	// Even on CPU, the model id must propagate to the command.
	if !strings.Contains(strings.Join(plan.Cmd, " "), "BAAI/bge-small-en-v1.5") {
		t.Errorf("model id missing from infinity CPU plan cmd: %v", plan.Cmd)
	}
}

// Nil-slice (as distinct from empty-slice) must also be accepted for
// CPU-friendly engines and rejected for GPU-only engines, because Go
// treats `nil` and `[]int{}` differently in JSON/proto deserialisation
// and we don't want a regression there.
func TestPrepareCpuFriendly_NilGPUIndicesAlsoAllowed(t *testing.T) {
	for _, name := range []string{"ollama", "infinity"} {
		r, _ := Get(name)
		if _, err := r.BuildPlan(BuildInput{
			DeploymentID: "d-nil",
			ArtifactURI:  "hf://org/m",
			GPUIndices:   nil,
			HostPort:     19000,
		}); err != nil {
			t.Errorf("%s with nil GPUIndices should be allowed: %v", name, err)
		}
	}
}

// Negative GPU indices must still reject even on CPU-friendly engines —
// a negative entry is always an input bug, never an intentional CPU run.
func TestPrepareCpuFriendly_StillRejectsNegativeIndex(t *testing.T) {
	r, _ := Get("ollama")
	if _, err := r.BuildPlan(BuildInput{
		DeploymentID: "d",
		ArtifactURI:  "hf://m",
		GPUIndices:   []int{-1},
		HostPort:     19000,
	}); err == nil {
		t.Errorf("ollama with negative GPU index must still reject")
	}
}

func TestBuildPlan_HostPortRange(t *testing.T) {
	r, _ := Get("vllm")
	for _, p := range []int{0, -1, 65536, 99999} {
		if _, err := r.BuildPlan(BuildInput{
			DeploymentID: "d", ArtifactURI: "hf://o/m", GPUIndices: []int{0}, HostPort: p,
		}); err == nil {
			t.Errorf("expected error for HostPort=%d", p)
		}
	}
	if _, err := r.BuildPlan(BuildInput{
		DeploymentID: "d", ArtifactURI: "hf://o/m", GPUIndices: []int{0}, HostPort: 1,
	}); err != nil {
		t.Errorf("expected ok for HostPort=1: %v", err)
	}
	if _, err := r.BuildPlan(BuildInput{
		DeploymentID: "d", ArtifactURI: "hf://o/m", GPUIndices: []int{0}, HostPort: 65535,
	}); err != nil {
		t.Errorf("expected ok for HostPort=65535: %v", err)
	}
}

func TestDiffusionBuildPlan_ImageAndCmd(t *testing.T) {
	t.Setenv("INFERIA_IMAGE_INFERIA_DIFFUSION", testEngine)
	r, err := Get("inferia-diffusion")
	if err != nil {
		t.Fatalf("Get(inferia-diffusion): %v", err)
	}
	plan, err := r.BuildPlan(BuildInput{
		DeploymentID: "d-diff",
		ArtifactURI:  "hf://stabilityai/sdxl-turbo",
		GPUIndices:   []int{0},
		HostPort:     18000,
		Env:          map[string]string{"HF_TOKEN": "secret123"},
		Config: map[string]any{
			"model_type":        "image_generation",
			"trust_remote_code": true,
			"model_offload":     true,
			"group_offload":     false,
		},
	})
	if err != nil {
		t.Fatalf("BuildPlan: %v", err)
	}
	if plan.Image != testEngine {
		t.Errorf("image = %q", plan.Image)
	}
	got := strings.Join(plan.Cmd, " ")
	for _, want := range []string{
		"inferiadiffusion serve",
		"--model stabilityai/sdxl-turbo",
		"--host 0.0.0.0",
		"--port 8000",
		"--model-type image",
		"--trust-remote-code",
		"--model-offload",
	} {
		if !strings.Contains(got, want) {
			t.Errorf("cmd %q missing %q", got, want)
		}
	}
	if strings.Contains(got, "--group-offload") {
		t.Errorf("cmd %q should not contain --group-offload", got)
	}
	if plan.Env["HF_TOKEN"] != "secret123" {
		t.Errorf("HF_TOKEN missing from plan env")
	}
	if plan.ReadyPath != "/health" {
		t.Errorf("ReadyPath = %q", plan.ReadyPath)
	}
}

func TestDiffusionBuildPlan_VideoModelType(t *testing.T) {
	t.Setenv("INFERIA_IMAGE_INFERIA_DIFFUSION", testEngine)
	r, _ := Get("inferia-diffusion")
	plan, err := r.BuildPlan(BuildInput{
		DeploymentID: "d-vid",
		ArtifactURI:  "hf://Wan-AI/Wan2.1-T2V-1.3B",
		GPUIndices:   []int{0},
		HostPort:     18001,
		Config:       map[string]any{"model_type": "video_generation"},
	})
	if err != nil {
		t.Fatalf("BuildPlan: %v", err)
	}
	if !strings.Contains(strings.Join(plan.Cmd, " "), "--model-type video") {
		t.Errorf("expected --model-type video, got %v", plan.Cmd)
	}
}

func TestDiffusionBuildPlan_NoModelTypeOmitsFlag(t *testing.T) {
	t.Setenv("INFERIA_IMAGE_INFERIA_DIFFUSION", testEngine)
	r, _ := Get("inferia-diffusion")
	plan, err := r.BuildPlan(BuildInput{
		DeploymentID: "d-auto",
		ArtifactURI:  "hf://segmind/tiny-sd",
		GPUIndices:   []int{0},
		HostPort:     18002,
	})
	if err != nil {
		t.Fatalf("BuildPlan: %v", err)
	}
	if strings.Contains(strings.Join(plan.Cmd, " "), "--model-type") {
		t.Errorf("expected no --model-type flag when unset, got %v", plan.Cmd)
	}
}

func TestDiffusionBuildPlan_UnknownModelTypeOmitsFlag(t *testing.T) {
	t.Setenv("INFERIA_IMAGE_INFERIA_DIFFUSION", testEngine)
	// A present-but-unrecognized model_type (e.g. "audio") must omit the flag
	// and let the server auto-detect, not pass an invalid --model-type value.
	r, _ := Get("inferia-diffusion")
	plan, err := r.BuildPlan(BuildInput{
		DeploymentID: "d-unknown",
		ArtifactURI:  "hf://some/model",
		GPUIndices:   []int{0},
		HostPort:     18003,
		Config:       map[string]any{"model_type": "audio"},
	})
	if err != nil {
		t.Fatalf("BuildPlan: %v", err)
	}
	if strings.Contains(strings.Join(plan.Cmd, " "), "--model-type") {
		t.Errorf("expected no --model-type flag for unknown type, got %v", plan.Cmd)
	}
}

func TestDiffusionBuildPlan_BareImageAndVideoAliases(t *testing.T) {
	t.Setenv("INFERIA_IMAGE_INFERIA_DIFFUSION", testEngine)
	// The CP may send either the *_generation form or the bare image|video form.
	r, _ := Get("inferia-diffusion")
	for mt, want := range map[string]string{"image": "--model-type image", "video": "--model-type video"} {
		plan, err := r.BuildPlan(BuildInput{
			DeploymentID: "d-" + mt,
			ArtifactURI:  "hf://some/model",
			GPUIndices:   []int{0},
			HostPort:     18004,
			Config:       map[string]any{"model_type": mt},
		})
		if err != nil {
			t.Fatalf("BuildPlan(%q): %v", mt, err)
		}
		if !strings.Contains(strings.Join(plan.Cmd, " "), want) {
			t.Errorf("model_type=%q: expected %q, got %v", mt, want, plan.Cmd)
		}
	}
}

func TestDiffusionBuildPlan_ReadinessTimeoutGenerous(t *testing.T) {
	t.Setenv("INFERIA_IMAGE_INFERIA_DIFFUSION", testEngine)
	// Diffusion loads the model (multi-GB) before serving /health, so the
	// readiness window must be far larger than the 180s global default.
	r, _ := Get("inferia-diffusion")
	plan, err := r.BuildPlan(BuildInput{
		DeploymentID: "d-rt", ArtifactURI: "hf://stabilityai/sdxl-turbo",
		GPUIndices: []int{0}, HostPort: 18005,
	})
	if err != nil {
		t.Fatalf("BuildPlan: %v", err)
	}
	if plan.ReadinessTimeout < 1800*time.Second {
		t.Errorf("diffusion ReadinessTimeout = %v, want >= 1800s", plan.ReadinessTimeout)
	}
	// vllm should NOT set a per-recipe timeout (0 = use the worker global).
	rv, _ := Get("vllm")
	pv, _ := rv.BuildPlan(BuildInput{DeploymentID: "d", ArtifactURI: "hf://m", GPUIndices: []int{0}, HostPort: 18006})
	if pv.ReadinessTimeout != 0 {
		t.Errorf("vllm ReadinessTimeout = %v, want 0 (global default)", pv.ReadinessTimeout)
	}
}

func TestVLLMCheckpointControlsPrecision(t *testing.T) {
	const recipe = "vllm"
	r, _ := Get(recipe)
	for _, gpu := range []string{"Tesla T4", "NVIDIA L4", "NVIDIA L40S", "NVIDIA A100", "NVIDIA H100", "NVIDIA H200", "NVIDIA GH200"} {
		in := BuildInput{
			DeploymentID: "plain", ArtifactURI: "hf://org/prequantized-AWQ",
			GPUName: gpu, GPUIndices: []int{0}, HostPort: 19000,
			Config: map[string]any{"native_max_model_len": float64(2048)},
		}
		plan, err := r.BuildPlan(in)
		if err != nil {
			t.Fatal(err)
		}
		args := strings.Join(plan.Cmd, " ")
		for _, arg := range []string{"--quantization", "--dtype", "--kv-cache-dtype", "--native-max-model-len"} {
			if strings.Contains(args, arg) {
				t.Errorf("%s %s: unexpected %s: %s", recipe, gpu, arg, args)
			}
		}
		if !strings.Contains(args, "--max-model-len 2048") || !strings.Contains(args, "--enable-prefix-caching") {
			t.Error(args)
		}
	}
}

func TestVLLMExplicitSettingsSurviveWorkerDispatch(t *testing.T) {
	r, _ := Get("vllm")
	in := BuildInput{
		DeploymentID: "custom", ArtifactURI: "hf://org/model",
		GPUName: "NVIDIA H100", GPUIndices: []int{0, 1}, HostPort: 19000,
		Config: map[string]any{
			"dtype": "float16", "kv_cache_dtype": "fp8_e4m3", "quantization": "compressed-tensors",
			"max_num_batched_tokens": float64(2048), "enable_prefix_caching": false,
			"max_model_len": float64(8192), "native_max_model_len": float64(16384),
			"max_batch_size": 8, "max_input_length": 1024, "max_total_tokens": 8192,
		},
	}
	plan, err := r.BuildPlan(in)
	if err != nil {
		t.Fatal(err)
	}
	args := strings.Join(plan.Cmd, " ")
	for _, arg := range []string{"--dtype float16", "--kv-cache-dtype fp8_e4m3", "--quantization compressed-tensors",
		"--max-num-batched-tokens 2048", "--no-enable-prefix-caching", "--max-model-len 8192", "--tensor-parallel-size 2"} {
		if strings.Count(args, arg) != 1 {
			t.Errorf("expected %s once in %s", arg, args)
		}
	}
	for _, arg := range []string{"--enable-prefix-caching", "--native-max-model-len", "--max-batch-size", "--max-input-length", "--max-total-tokens"} {
		if strings.Contains(args, arg) {
			t.Errorf("unexpected %s in %s", arg, args)
		}
	}
	in.Config["native_max_model_len"] = 4096
	plan, err = r.BuildPlan(in)
	if err != nil || !strings.Contains(strings.Join(plan.Cmd, " "), "--max-model-len 4096") {
		t.Fatalf("cap: %v %v", plan.Cmd, err)
	}
	if in.Config["max_model_len"] != float64(8192) {
		t.Fatal("request was mutated")
	}
}

func TestVLLMRevision(t *testing.T) {
	sha := strings.Repeat("0abc", 10)
	const recipe = "vllm"
	r, _ := Get(recipe)
	in := BuildInput{DeploymentID: "pinned", ArtifactURI: "hf://org/m", GPUIndices: []int{0}, HostPort: 19000}
	plan, err := r.BuildPlan(in)
	if err != nil || strings.Contains(strings.Join(plan.Cmd, " "), "revision") || plan.PinnedModel != "" {
		t.Fatalf("legacy %s: %v, %v", recipe, plan, err)
	}
	in.Config = map[string]any{"revision": sha}
	plan, err = r.BuildPlan(in)
	if err != nil || plan.PinnedModel != in.ArtifactURI+"@"+sha {
		t.Fatalf("pinned %s: %v, %v", recipe, plan, err)
	}
	for _, flag := range []string{"--revision", "--tokenizer-revision", "--code-revision"} {
		if strings.Count(strings.Join(plan.Cmd, " "), flag+" "+sha) != 1 {
			t.Errorf("%s %s missing or repeated: %v", recipe, flag, plan.Cmd)
		}
	}
	in.ArtifactURI = "s3://bucket/model"
	if _, err := r.BuildPlan(in); err == nil {
		t.Fatal("accepted a Hugging Face revision for a non-HF model")
	}
}

func TestVLLMRejectsMalformedControls(t *testing.T) {
	r, _ := Get("vllm")
	for _, cfg := range []map[string]any{
		{"kv_cache_dtype": "int8"}, {"quantization": "--other"}, {"dtype": 42},
		{"native_max_model_len": -1}, {"max_num_batched_tokens": float64(1.5)},
		{"enable_prefix_caching": "false"}, {"max_num_batched_tokens": true},
		{"revision": "main"}, {"revision": ""}, {"revision": strings.Repeat("A", 40)},
		{"revision": true}, {"revision": []string{"main"}}, {"revision": nil},
	} {
		if _, err := r.BuildPlan(BuildInput{DeploymentID: "bad", ArtifactURI: "hf://org/m", GPUIndices: []int{0}, HostPort: 19000, Config: cfg}); err == nil {
			t.Errorf("accepted %v", cfg)
		}
	}
}
