package runtime

import (
	"context"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/runtime/dockerclient"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/runtime/dockerclient/fake"
)

func recoveryRuntime(fc *fake.Client, probe func(string) bool) *Runtime {
	return New(Config{
		WorkerID: "pool/worker", Docker: fc, Network: "models",
		ReadinessProbe: probe, ReadinessTimeout: 100 * time.Millisecond,
		ReadinessPollInterval: time.Millisecond,
	})
}

func waitState(t *testing.T, r *Runtime, id string, want State) {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		if r.StatusOf(id) == want {
			return
		}
		time.Sleep(time.Millisecond)
	}
	t.Fatalf("deployment %s: got %v, want %v", id, r.StatusOf(id), want)
}

func seedModel(t *testing.T, fc *fake.Client) *Runtime {
	t.Helper()
	r := recoveryRuntime(fc, okProbe)
	plan := samplePlan("dep")
	plan.HostPort, plan.Recipe = 0, "vllm"
	plan.Env = map[string]string{"HF_TOKEN": "fake-secret"}
	plan.PinnedModel = "hf://private/model@version"
	if _, err := r.LoadModel(t.Context(), "dep", plan); err != nil {
		t.Fatal(err)
	}
	for _, v := range fc.Created[0].Labels {
		if strings.Contains(v, "fake-secret") || strings.Contains(v, "private/model") {
			t.Fatal("recovery labels contain private model data")
		}
	}
	return r
}

func TestRecoverAfterRestart(t *testing.T) {
	for _, tt := range []struct {
		name               string
		hostReboot, bridge bool
		endpoint           string
		starts             int
	}{
		{"worker", false, false, "http://127.0.0.1:19000", 1},
		{"host", true, false, "http://127.0.0.1:19000", 2},
		{"compose", true, true, "http://inferia-vllm-dep:8000", 2},
	} {
		t.Run(tt.name, func(t *testing.T) {
			fc := fake.New()
			fc.Bridge = tt.bridge
			ctx := t.Context()
			before := seedModel(t, fc)
			cid := before.ContainerForDeployment("dep")
			if before.EndpointURL("dep") != tt.endpoint {
				t.Fatalf("unexpected initial route %s", before.EndpointURL("dep"))
			}
			if tt.hostReboot {
				fc.MarkExited(cid, 0)
			}
			r := recoveryRuntime(fc, func(url string) bool { return url == tt.endpoint+"/health" })
			if err := r.Discover(ctx); err != nil {
				t.Fatal(err)
			}
			r.Reconcile(ctx, nil) // controller predating the snapshot protocol
			if r.EndpointURL("dep") != "" || len(r.LoadedDeployments()) > 0 || r.ContainerForDeployment("dep") != "" {
				t.Fatal("published a route before assignment confirmation")
			}
			// Reserve the old port even while the original model is stopped.
			plan := samplePlan("other")
			plan.HostPort = 0
			r.cfg.ReadinessProbe = okProbe
			if _, err := r.LoadModel(ctx, "other", plan); err != nil || fc.Created[1].PortBinding.HostPort != "19001" {
				t.Fatalf("port collision: %v", err)
			}
			if err := r.UnloadModel(ctx, "other"); err != nil {
				t.Fatal(err)
			}
			r.cfg.ReadinessProbe = func(url string) bool { return url == tt.endpoint+"/health" }
			r.Reconcile(ctx, map[string]string{"dep": "RUNNING"})
			waitState(t, r, "dep", StateRunning)
			if r.EndpointURL("dep") != tt.endpoint || r.ContainerForDeployment("dep") != cid || len(fc.Started) != tt.starts+1 || len(fc.Created) != 2 {
				t.Fatalf("recovery: endpoint=%q, starts=%v, creates=%d", r.EndpointURL("dep"), fc.Started, len(fc.Created))
			}
			if recipe, _, _, _, _, _ := r.DeploymentInfo("dep"); recipe != "vllm" {
				t.Fatal("lost telemetry identity")
			}
			plan = samplePlan("dep")
			if _, err := r.LoadModel(ctx, "dep", plan); err == nil {
				t.Fatal("accepted another model revision")
			}
			plan.PinnedModel = "hf://private/model@version"
			if _, err := r.LoadModel(ctx, "dep", plan); err != nil || len(fc.Created) != 2 {
				t.Fatalf("replay created a second model: %v", err)
			}
			if err := r.UnloadModel(ctx, "dep"); err != nil {
				t.Fatal(err)
			}
			if p, _ := r.ports.Next(); p != 19000 {
				t.Fatalf("leaked recovered port: got %d", p)
			}
		})
	}
}

func TestRecoveryRespectsOfflineStopAndWorkerScope(t *testing.T) {
	fc := fake.New()
	before := seedModel(t, fc)
	ctx := t.Context()
	cid := before.ContainerForDeployment("dep")
	fc.MarkExited(cid, 0)
	foreign := recoveryRuntime(fc, okProbe)
	foreign.cfg.WorkerID = "another-pool/worker"
	if err := foreign.Discover(ctx); err != nil || foreign.StatusOf("dep") != StateAbsent {
		t.Fatalf("foreign inventory visible: %v", err)
	}
	if _, err := foreign.LoadModel(ctx, "dep", samplePlan("dep")); err == nil {
		t.Fatal("replaced another worker's container")
	}
	r := recoveryRuntime(fc, okProbe)
	if err := r.Discover(ctx); err != nil {
		t.Fatal(err)
	}
	r.Reconcile(ctx, map[string]string{"dep": "unknown"})
	if r.StatusOf("dep") != StatePending {
		t.Fatal("malformed assignment modified the container")
	}
	r.Reconcile(ctx, map[string]string{})
	waitState(t, r, "dep", StateAbsent)
	if len(fc.Started) != 1 || len(fc.Removed) != 1 || fc.Removed[0] != cid {
		t.Fatal("unassigned model revived or left on disk")
	}
}

func TestReconcileKeepsHealthyRouteOnControllerReconnect(t *testing.T) {
	fc := fake.New()
	r := seedModel(t, fc)
	ctx := t.Context()
	// A live worker reconnects to the restarted controller. No downtime,
	// duplicate load or pull, followed by immediate revocation on a stop.
	r.Reconcile(ctx, map[string]string{"dep": "RUNNING"})
	if r.EndpointURL("dep") == "" {
		t.Fatal("healthy route disappeared")
	}
	r.Reconcile(ctx, map[string]string{})
	if r.EndpointURL("dep") != "" {
		t.Fatal("revoked deployment still accepts requests")
	}
	waitState(t, r, "dep", StateAbsent)
	if len(fc.Started) != 1 || len(fc.Created) != 1 {
		t.Fatal("controller reconnect reloaded the model")
	}
}

func TestRecoveryReadinessFailureAndUnload(t *testing.T) {
	fc := fake.New()
	seedModel(t, fc)
	ctx := t.Context()
	r := recoveryRuntime(fc, func(string) bool { return false })
	if err := r.Discover(ctx); err != nil {
		t.Fatal(err)
	}
	r.Reconcile(ctx, map[string]string{"dep": "RUNNING"})
	waitState(t, r, "dep", StateFailed)
	if r.EndpointURL("dep") != "" || len(fc.Removed) != 0 {
		t.Fatal("unhealthy model was routed or destroyed")
	}
	r.Reconcile(ctx, map[string]string{"dep": "RUNNING"})
	waitState(t, r, "dep", StateStarting)
	if err := r.UnloadModel(ctx, "dep"); err != nil || r.StatusOf("dep") != StateAbsent {
		t.Fatalf("unload during recovery failed: %v", err)
	}
	if len(fc.Started) != 1 || len(fc.Removed) != 1 {
		t.Fatal("unload did not take precedence")
	}
}

func TestRecoveryDoesNotAdoptLegacyOrUnmanagedContainers(t *testing.T) {
	ctx := t.Context()
	fc := fake.New()
	plan := samplePlan("dep")
	legacy, err := dockerclient.BuildContainerSpec(plan, "models")
	if err != nil {
		t.Fatal(err)
	}
	cid, err := fc.Create(ctx, legacy)
	if err != nil {
		t.Fatal(err)
	}
	r := recoveryRuntime(fc, okProbe)
	if err := r.Discover(ctx); err != nil || r.StatusOf("dep") != StateAbsent {
		t.Fatal("legacy unscoped container adopted")
	}
	if _, err := r.LoadModel(ctx, "dep", plan); err == nil {
		t.Fatal("legacy container was replaced")
	}
	if _, err := fc.Inspect(ctx, cid); err != nil {
		t.Fatal("legacy container removed")
	}
	fc.InspectErr = errors.New("docker offline")
	if err := r.Discover(ctx); err == nil {
		t.Fatal("failed discovery reported success")
	}
}

func TestInterruptedDeploymentWaitsForLoadReplay(t *testing.T) {
	fc := fake.New()
	seedModel(t, fc)
	ctx := t.Context()
	r := recoveryRuntime(fc, okProbe)
	if err := r.Discover(ctx); err != nil {
		t.Fatal(err)
	}
	disconnected, cancel := context.WithCancel(ctx)
	cancel()
	r.Reconcile(disconnected, map[string]string{})
	r.Reconcile(ctx, map[string]string{"dep": "DEPLOYING"})
	if r.StatusOf("dep") != StatePending {
		t.Fatal("deployment started without its load command")
	}
	plan := samplePlan("dep")
	plan.PinnedModel = "hf://private/model@version"
	if _, err := r.LoadModel(ctx, "dep", plan); err != nil || r.StatusOf("dep") != StateRunning || len(fc.Created) != 1 {
		t.Fatalf("replay failed: %v", err)
	}
}
