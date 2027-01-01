package runtime

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/runtime/dockerclient"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/runtime/dockerclient/fake"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/runtime/recipes"
)

func newRT(t *testing.T, fc *fake.Client, probe func(url string) bool) *Runtime {
	t.Helper()
	return New(Config{
		WorkerID:              "pool/worker",
		Docker:                fc,
		Network:               "inferia-models",
		PullTimeout:           5 * time.Second,
		ReadinessTimeout:      2 * time.Second,
		ReadinessPollInterval: 10 * time.Millisecond,
		ReadinessProbe:        probe,
		HostPortAllocator:     fixedPort(19000),
	})
}

func fixedPort(p int) func() (int, error) { return func() (int, error) { return p, nil } }

func okProbe(url string) bool { return true }

func samplePlan(deploymentID string) recipes.Plan {
	r, _ := recipes.Get("vllm")
	plan, _ := r.BuildPlan(recipes.BuildInput{
		DeploymentID: deploymentID,
		ArtifactURI:  "hf://meta/m",
		GPUIndices:   []int{0},
		HostPort:     19000,
	})
	return plan
}

func TestLoadModel_HappyPath(t *testing.T) {
	fc := fake.New()
	rt := newRT(t, fc, okProbe)

	res, err := rt.LoadModel(context.Background(), "dep-1", samplePlan("dep-1"))
	if err != nil {
		t.Fatalf("%v", err)
	}
	if res.EndpointURL == "" || !strings.Contains(res.EndpointURL, "19000") {
		t.Errorf("endpoint: %q", res.EndpointURL)
	}
	if len(fc.Pulled) != 1 {
		t.Errorf("expected 1 pull, got %d", len(fc.Pulled))
	}
	if len(fc.Created) != 1 || len(fc.Started) != 1 {
		t.Errorf("expected 1 create + 1 start")
	}
	if !contains(rt.LoadedDeployments(), "dep-1") {
		t.Errorf("LoadedDeployments missing dep-1: %v", rt.LoadedDeployments())
	}
}

func TestLoadModel_Idempotent(t *testing.T) {
	fc := fake.New()
	rt := newRT(t, fc, okProbe)
	ctx := context.Background()

	res1, err := rt.LoadModel(ctx, "dep-1", samplePlan("dep-1"))
	if err != nil {
		t.Fatalf("%v", err)
	}
	res2, err := rt.LoadModel(ctx, "dep-1", samplePlan("dep-1"))
	if err != nil {
		t.Fatalf("%v", err)
	}
	if res1.EndpointURL != res2.EndpointURL {
		t.Errorf("endpoint changed: %q vs %q", res1.EndpointURL, res2.EndpointURL)
	}
	if len(fc.Pulled) != 1 {
		t.Errorf("expected pull called once across two loads, got %d", len(fc.Pulled))
	}
}

func TestLoadModel_PinnedModelIdentity(t *testing.T) {
	fc := fake.New()
	rt := newRT(t, fc, okProbe)
	ctx := context.Background()
	plan := samplePlan("pinned")
	plan.PinnedModel = "hf://org/model@" + strings.Repeat("a", 40)
	for range 2 {
		if _, err := rt.LoadModel(ctx, "pinned", plan); err != nil {
			t.Fatal(err)
		}
	}
	for _, other := range []string{"", "hf://org/model@" + strings.Repeat("b", 40), "hf://org/other@" + strings.Repeat("a", 40)} {
		plan.PinnedModel = other
		if _, err := rt.LoadModel(ctx, "pinned", plan); err == nil {
			t.Fatal("reused a deployment with a different pinned model")
		}
	}
	if len(fc.Pulled) != 1 || rt.StatusOf("pinned") != StateRunning {
		t.Fatal("a rejected pin change must leave the existing deployment intact")
	}
}

func TestLoadModel_PullFailureNoLeak(t *testing.T) {
	fc := fake.New()
	fc.PullErr = errors.New("registry boom")
	rt := newRT(t, fc, okProbe)

	_, err := rt.LoadModel(context.Background(), "dep-1", samplePlan("dep-1"))
	if err == nil {
		t.Fatalf("expected error")
	}
	if len(fc.Created) != 0 {
		t.Errorf("no container should be created on pull failure")
	}
	if contains(rt.LoadedDeployments(), "dep-1") {
		t.Errorf("failed deployment should not be in LoadedDeployments")
	}
}

func TestLoadModel_ReadinessTimeoutCleansUp(t *testing.T) {
	fc := fake.New()
	rt := newRT(t, fc, func(url string) bool { return false }) // never ready

	_, err := rt.LoadModel(context.Background(), "dep-1", samplePlan("dep-1"))
	if err == nil {
		t.Fatalf("expected timeout error")
	}
	// Container should have been removed.
	if len(fc.Removed) != 1 {
		t.Errorf("expected 1 remove on readiness fail, got %d", len(fc.Removed))
	}
	if contains(rt.LoadedDeployments(), "dep-1") {
		t.Errorf("failed deployment should not be in LoadedDeployments")
	}
}

// A prior attempt can leave a container occupying the deployment's fixed name
// (e.g. a control-plane restart cancelled the request ctx mid-load so cleanup
// was skipped). load_model must clear it first and succeed, instead of failing
// forever with "container name already in use" and a stuck-DEPLOYING deploy.
func TestLoadModel_ClearsStaleSameNameContainer(t *testing.T) {
	fc := fake.New()
	rt := newRT(t, fc, okProbe)
	ctx := context.Background()

	plan := samplePlan("dep-1")
	// Seed the orphaned leftover container under the deployment's name.
	spec := &dockerclient.ContainerSpec{Name: plan.ContainerName, Labels: map[string]string{
		"inferia.managed_by": "inferia-worker", "inferia.worker": "pool/worker", "inferia.deployment_id": "dep-1",
	}}
	if _, err := fc.Create(ctx, spec); err != nil {
		t.Fatalf("seed stale container: %v", err)
	}

	// Without remove-before-create this fails: "container name already in use".
	res, err := rt.LoadModel(ctx, "dep-1", plan)
	if err != nil {
		t.Fatalf("LoadModel must succeed after clearing the stale container: %v", err)
	}
	if res.EndpointURL == "" {
		t.Fatalf("expected an endpoint URL")
	}
	if !contains(fc.RemovedByName, plan.ContainerName) {
		t.Errorf("expected RemoveByName(%q), got %v", plan.ContainerName, fc.RemovedByName)
	}
	if rt.StatusOf("dep-1") != StateRunning {
		t.Errorf("expected running, got %v", rt.StatusOf("dep-1"))
	}
}

// When the request ctx is cancelled mid-load (control-plane channel dropped),
// the failure-path cleanup must still remove the just-created container via a
// fresh ctx (cleanupCtx). Otherwise the container leaks, its name is taken, and
// every subsequent re-drive conflicts — the original stuck-DEPLOYING bug.
func TestLoadModel_CleanupSurvivesCancelledRequestCtx(t *testing.T) {
	fc := fake.New()
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	rt := newRT(t, fc, func(string) bool {
		cancel() // disconnect after container start
		return false
	})

	plan := samplePlan("dep-1")
	if _, err := rt.LoadModel(ctx, "dep-1", plan); !errors.Is(err, context.Canceled) {
		t.Fatalf("expected cancellation, got %v", err)
	}
	if len(fc.Removed) != 1 {
		t.Fatalf("container not cleaned up on cancelled ctx (name would leak); Removed=%v", fc.Removed)
	}
	// Name freed → recreating with the same name must not conflict.
	if _, err := fc.Create(context.Background(), &dockerclient.ContainerSpec{Name: plan.ContainerName}); err != nil {
		t.Errorf("name should be free after cleanup, got %v", err)
	}
}

type stalledPull struct {
	*fake.Client
	entered chan struct{}
}

func (c *stalledPull) Pull(ctx context.Context, image string, progress func(string)) error {
	close(c.entered)
	<-ctx.Done()
	return ctx.Err()
}

func TestWithdrawDuringInitialLoad(t *testing.T) {
	for _, phase := range []string{"pull", "readiness", "failed removal"} {
		t.Run(phase, func(t *testing.T) {
			fc := fake.New()
			entered := make(chan struct{})
			r := recoveryRuntime(fc, okProbe)
			if phase == "pull" {
				r.cfg.Docker = &stalledPull{fc, entered}
			} else {
				if phase == "failed removal" {
					fc.RemoveErr = errors.New("docker unavailable")
				}
				var once sync.Once
				r.cfg.ReadinessProbe = func(string) bool {
					once.Do(func() { close(entered) })
					return false
				}
				r.cfg.ReadinessPollInterval = time.Hour
			}
			ctx, cancel := context.WithCancel(t.Context())
			defer cancel()
			done := make(chan error, 1)
			go func() {
				_, err := r.LoadModel(ctx, "dep", samplePlan("dep"))
				done <- err
			}()
			select {
			case <-entered:
			case <-time.After(2 * time.Second):
				t.Fatal("load did not reach the expected phase")
			}

			stopped := make(chan error, 1)
			if phase == "readiness" {
				r.Reconcile(ctx, map[string]string{})
				stopped <- nil
			} else {
				go func() { stopped <- r.UnloadModel(ctx, "dep") }()
			}
			select {
			case err := <-done:
				if !errors.Is(err, context.Canceled) {
					t.Fatalf("load returned %v, want cancellation", err)
				}
			case <-time.After(time.Second):
				t.Fatalf("withdrawal did not interrupt %s", phase)
			}
			select {
			case err := <-stopped:
				if phase == "failed removal" {
					if !errors.Is(err, fc.RemoveErr) || r.StatusOf("dep") != StateStopping || r.ports.Reserve(19000) {
						t.Fatalf("unload must report removal failure and retain the port, got %v", err)
					}
					fc.RemoveErr = nil
					if err := r.UnloadModel(ctx, "dep"); err != nil {
						t.Fatal(err)
					}
				} else if err != nil {
					t.Fatal(err)
				}
			case <-time.After(time.Second):
				t.Fatal("unload did not complete")
			}
			waitState(t, r, "dep", StateAbsent)
			if ctx.Err() != nil || r.EndpointURL("dep") != "" || !r.ports.Reserve(19000) {
				t.Fatal("withdrawal affected the controller or leaked a route or port")
			}
			if phase == "pull" && len(fc.Created) != 0 {
				t.Fatal("created a container after the assignment ended")
			}
			if phase == "readiness" && (len(fc.Stopped) != 1 || len(fc.Removed) != 1) {
				t.Fatal("expected one teardown of the unready container")
			}
		})
	}
}

type observingDocker struct {
	*fake.Client
	beforeStop func(int)
}

func (c *observingDocker) Stop(ctx context.Context, id string, seconds int) error {
	c.beforeStop(seconds)
	return c.Client.Stop(ctx, id, seconds)
}

func TestUnloadModel_DrainBudgetAndAdmission(t *testing.T) {
	t.Setenv("INFERIA_IMAGE_VLLM_OMNI", "mirror.example/omni@sha256:"+strings.Repeat("a", 64))
	for _, name := range []string{"vllm", "vllm-omni"} {
		t.Run(name, func(t *testing.T) {
			fc := fake.New()
			rt := newRT(t, fc, okProbe)
			r, _ := recipes.Get(name)
			plan, err := r.BuildPlan(recipes.BuildInput{
				DeploymentID: "dep", ArtifactURI: "hf://org/model", GPUIndices: []int{0}, HostPort: 19000,
			})
			if err != nil {
				t.Fatal(err)
			}
			args := strings.Join(plan.Cmd, " ")
			want := 10
			if name == "vllm" {
				want = 105
				if !strings.Contains(args, "--shutdown-timeout 90") {
					t.Fatal(args)
				}
			} else if strings.Contains(args, "--shutdown-timeout") {
				t.Fatalf("unexpected flag on Omni: %s", args)
			}
			rt.cfg.Docker = &observingDocker{fc, func(seconds int) {
				if seconds != want || rt.StatusOf("dep") != StateStopping || rt.EndpointURL("dep") != "" {
					t.Fatalf("stop timeout=%d state=%v endpoint=%q", seconds, rt.StatusOf("dep"), rt.EndpointURL("dep"))
				}
			}}
			if _, err := rt.LoadModel(t.Context(), "dep", plan); err != nil {
				t.Fatal(err)
			}
			if rt.EndpointURL("dep") == "" || fc.Created[0].StopTimeoutSeconds != plan.StopTimeoutSeconds {
				t.Fatal("container launch did not preserve the recipe timeout")
			}
			if err := rt.UnloadModel(t.Context(), "dep"); err != nil || len(fc.Stopped) != 1 {
				t.Fatalf("unload err=%v, stops=%v", err, fc.Stopped)
			}
		})
	}
}

func TestUnloadModel_StopsAndRemoves(t *testing.T) {
	fc := fake.New()
	rt := newRT(t, fc, okProbe)
	ctx := context.Background()

	if _, err := rt.LoadModel(ctx, "dep-1", samplePlan("dep-1")); err != nil {
		t.Fatalf("%v", err)
	}
	if err := rt.UnloadModel(ctx, "dep-1"); err != nil {
		t.Fatalf("%v", err)
	}
	if len(fc.Stopped) != 1 || len(fc.Removed) != 1 {
		t.Errorf("expected stop+remove")
	}
	if contains(rt.LoadedDeployments(), "dep-1") {
		t.Errorf("dep-1 still in LoadedDeployments after unload")
	}
}

func TestUnloadModel_AbsentOK(t *testing.T) {
	fc := fake.New()
	rt := newRT(t, fc, okProbe)
	if err := rt.UnloadModel(context.Background(), "nope"); err != nil {
		t.Errorf("Unload of absent should be ok, got %v", err)
	}
}

func TestStatusOf(t *testing.T) {
	fc := fake.New()
	rt := newRT(t, fc, okProbe)
	if rt.StatusOf("dep-1") != StateAbsent {
		t.Errorf("expected absent")
	}
	_, _ = rt.LoadModel(context.Background(), "dep-1", samplePlan("dep-1"))
	if rt.StatusOf("dep-1") != StateRunning {
		t.Errorf("expected running, got %v", rt.StatusOf("dep-1"))
	}
}

func TestEndpointURL(t *testing.T) {
	fc := fake.New()
	rt := newRT(t, fc, okProbe)
	if rt.EndpointURL("nope") != "" {
		t.Errorf("expected empty")
	}
	_, _ = rt.LoadModel(context.Background(), "dep-1", samplePlan("dep-1"))
	if !strings.Contains(rt.EndpointURL("dep-1"), "19000") {
		t.Errorf("expected port 19000, got %q", rt.EndpointURL("dep-1"))
	}
}

func TestLoadModel_RealProbeAgainstHTTPServer(t *testing.T) {
	// Verify the default HTTP probe path with a real httptest server.
	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/health" {
			w.WriteHeader(200)
			return
		}
		w.WriteHeader(404)
	}))
	defer ts.Close()
	if !httpProbe(ts.URL + "/health") {
		t.Errorf("expected probe to pass")
	}
	if httpProbe(ts.URL + "/not-there") {
		t.Errorf("expected probe to fail on 404")
	}
	if httpProbe("http://127.0.0.1:1") {
		t.Errorf("expected probe to fail on dial error")
	}
}

func TestConcurrentLoad_Serialised(t *testing.T) {
	fc := fake.New()
	rt := newRT(t, fc, okProbe)
	ctx := context.Background()

	// 50 concurrent LoadModel calls for the same deployment id should result
	// in exactly one underlying Create.
	var wg sync.WaitGroup
	for i := 0; i < 50; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			_, _ = rt.LoadModel(ctx, "dep-x", samplePlan("dep-x"))
		}()
	}
	wg.Wait()
	if got := len(fc.Created); got != 1 {
		t.Errorf("expected 1 Create call, got %d", got)
	}
}

func TestPortAllocator_AutoAssigns(t *testing.T) {
	a := NewPortAllocator(20000, 20100)
	seen := map[int]bool{}
	for i := 0; i < 5; i++ {
		p, err := a.Next()
		if err != nil {
			t.Fatalf("%v", err)
		}
		if seen[p] {
			t.Errorf("duplicate port %d", p)
		}
		seen[p] = true
	}
}

func TestPortAllocator_Exhaustion(t *testing.T) {
	a := NewPortAllocator(20000, 20001)
	if _, err := a.Next(); err != nil {
		t.Fatalf("%v", err)
	}
	if _, err := a.Next(); err != nil {
		t.Fatalf("%v", err)
	}
	if _, err := a.Next(); err == nil {
		t.Errorf("expected exhaustion error")
	}
}

func TestPortAllocator_Release(t *testing.T) {
	a := NewPortAllocator(20000, 20001)
	p1, _ := a.Next()
	p2, _ := a.Next()
	if _, err := a.Next(); err == nil {
		t.Fatalf("expected exhaustion")
	}
	a.Release(p1)
	p3, err := a.Next()
	if err != nil {
		t.Fatalf("%v", err)
	}
	if p3 != p1 {
		t.Errorf("expected released %d back, got %d", p1, p3)
	}
	_ = p2
}

func TestEnsureNetwork_OnNew(t *testing.T) {
	fc := fake.New()
	rt := newRT(t, fc, okProbe)
	if err := rt.EnsureNetwork(context.Background()); err != nil {
		t.Fatalf("%v", err)
	}
	if len(fc.NetworksCreated) != 1 || fc.NetworksCreated[0] != "inferia-models" {
		t.Errorf("nets created: %v", fc.NetworksCreated)
	}
}

func TestPing(t *testing.T) {
	fc := fake.New()
	rt := newRT(t, fc, okProbe)
	if err := rt.Ping(context.Background()); err != nil {
		t.Fatalf("%v", err)
	}
	if fc.Pinged != 1 {
		t.Errorf("expected 1 ping, got %d", fc.Pinged)
	}
}

func contains(ss []string, want string) bool {
	for _, s := range ss {
		if s == want {
			return true
		}
	}
	return false
}

// silence unused warning when only some tests reference these types
var _ dockerclient.Client = (*fake.Client)(nil)

// ollamaSamplePlan builds a minimal ollama Plan for integration tests.
// deploymentID is omitted — it is passed separately to LoadModel.
func ollamaSamplePlan(containerName, model string, port int) recipes.Plan {
	return recipes.Plan{
		Image:         "ollama/ollama:latest",
		ContainerName: containerName,
		Cmd:           []string{"serve"},
		Env:           map[string]string{"INFERIA_OLLAMA_MODEL": model},
		ContainerPort: port,
		HostPort:      port,
		ReadyPath:     "/",
	}
}

func TestLoadModel_OllamaPullsAfterReady(t *testing.T) {
	// Stand up a fake ollama server that records the pull.
	var pulled int
	pullSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/pull" {
			pulled++
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write([]byte(`{"status":"success"}`))
			return
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer pullSrv.Close()

	u, err := url.Parse(pullSrv.URL)
	if err != nil {
		t.Fatalf("parse pull url: %v", err)
	}
	_, portStr, _ := strings.Cut(u.Host, ":")
	var port int
	_, _ = fmt.Sscanf(portStr, "%d", &port)

	fc := fake.New()
	rt := newRT(t, fc, okProbe)

	// Regression guard (server misbehaving / NXDOMAIN under --network host):
	// the pull MUST reach the host-bound port (AdvertiseHost:HostPort), NOT the
	// bridge ContainerName. ContainerName is deliberately a bogus, unresolvable
	// name here; HostPort points at the fake ollama server (on 127.0.0.1, the
	// default AdvertiseHost). If the pull regressed to dialing ContainerName,
	// this test would fail to reach the server and `pulled` would stay 0.
	plan := ollamaSamplePlan("inferia-ollama-bridge-unresolvable", "qwen3:0.6b", port)

	_, err = rt.LoadModel(context.Background(), "dep-1", plan)
	if err != nil {
		t.Fatalf("LoadModel: %v", err)
	}
	if pulled != 1 {
		t.Errorf("ollama /api/pull called %d times, want 1", pulled)
	}
	if !contains(rt.LoadedDeployments(), "dep-1") {
		t.Errorf("deployment not loaded after successful pull")
	}
}

func TestLoadModel_OllamaPullFailure_CleansUp(t *testing.T) {
	// Server returns 4xx for /api/pull → no retry, immediate failure.
	pullSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/pull" {
			w.WriteHeader(http.StatusNotFound)
			_, _ = w.Write([]byte(`{"error":"manifest not found"}`))
			return
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer pullSrv.Close()

	u, _ := url.Parse(pullSrv.URL)
	_, portStr, _ := strings.Cut(u.Host, ":")
	var port int
	_, _ = fmt.Sscanf(portStr, "%d", &port)

	fc := fake.New()
	rt := newRT(t, fc, okProbe)

	plan := ollamaSamplePlan("inferia-ollama-dep-1", "qwen3:0.6b", port)
	plan.ContainerName = u.Hostname()

	_, err := rt.LoadModel(context.Background(), "dep-1", plan)
	if err == nil {
		t.Fatalf("expected pull failure, got nil")
	}
	if !strings.Contains(err.Error(), "ollama pull-after-ready") {
		t.Errorf("error %q does not mention pull-after-ready", err)
	}
	if len(fc.Removed) != 1 {
		t.Errorf("expected 1 container remove on pull failure, got %d", len(fc.Removed))
	}
	if contains(rt.LoadedDeployments(), "dep-1") {
		t.Errorf("failed deployment should not be loaded")
	}
}

func TestLoadModel_NonOllamaRecipe_DoesNotPull(t *testing.T) {
	// Track pulls; vllm should never hit /api/pull.
	pullSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/pull" {
			t.Errorf("vllm recipe must not call /api/pull")
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer pullSrv.Close()

	fc := fake.New()
	rt := newRT(t, fc, okProbe)
	_, err := rt.LoadModel(context.Background(), "dep-1", samplePlan("dep-1")) // vllm
	if err != nil {
		t.Fatalf("%v", err)
	}
}

// A node with no route to a registry can only start an image it already has.
func TestLoadModel_SkipsPullWhenImageIsPresent(t *testing.T) {
	fc := fake.New()
	fc.ImagesPresent = []string{samplePlan("dep-1").Image}
	// Any pull would fail, as it does on a node with no egress.
	fc.PullErr = errors.New("no route to registry")
	rt := newRT(t, fc, okProbe)

	if _, err := rt.LoadModel(context.Background(), "dep-1", samplePlan("dep-1")); err != nil {
		t.Fatalf("a present image should start without a pull: %v", err)
	}
	if len(fc.Pulled) != 0 {
		t.Errorf("pull was attempted for an image already on the node: %v", fc.Pulled)
	}
	if len(fc.Created) != 1 {
		t.Errorf("expected the container to be created, got %d", len(fc.Created))
	}
}

// A failure to check must not block a start that would otherwise work.
func TestLoadModel_ImageExistsErrorFallsBackToPull(t *testing.T) {
	fc := fake.New()
	fc.ImageExistsErr = errors.New("docker daemon hiccup")
	rt := newRT(t, fc, okProbe)

	if _, err := rt.LoadModel(context.Background(), "dep-1", samplePlan("dep-1")); err != nil {
		t.Fatalf("expected the pull path to still run: %v", err)
	}
	if len(fc.Pulled) != 1 {
		t.Errorf("expected one pull, got %d", len(fc.Pulled))
	}
}

func TestLocalOnlyNeverPullsOnMissOrInspectionFailure(t *testing.T) {
	for _, failure := range []error{nil, errors.New("daemon unavailable")} {
		fc := fake.New()
		fc.ImageExistsErr = failure
		rt := New(Config{Docker: fc, LocalImagesOnly: true, ReadinessProbe: okProbe})
		if _, err := rt.LoadModel(context.Background(), "dep", samplePlan("dep")); err == nil || len(fc.Pulled) > 0 || len(fc.Created) > 0 {
			t.Fatal("offline model load must fail without pulling or creating a container")
		}
	}
}
