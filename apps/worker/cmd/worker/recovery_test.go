package main

import (
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/config"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/runtime"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/runtime/dockerclient"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/runtime/recipes"
)

// Exercise SDK serialization, the label round trip and authenticated HTTP
// forwarding on loopback. Only the Docker daemon and model engine are stubs.
func TestWorkerRestartThroughDockerSDKAndProxy(t *testing.T) {
	model := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/health":
			w.WriteHeader(http.StatusOK)
		case "/v1/models":
			io.WriteString(w, `{"data":[{"id":"test-model"}]}`)
		default:
			http.NotFound(w, r)
		}
	}))
	defer model.Close()

	var mu sync.Mutex
	var configJSON map[string]any
	running, starts := false, 0
	daemon := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		defer mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		path := strings.TrimPrefix(r.URL.Path, "/v1.43")
		switch {
		case path == "/_ping":
			w.Header().Set("API-Version", "1.43")
		case strings.HasPrefix(path, "/images/"):
			io.WriteString(w, `{"Id":"image"}`)
		case path == "/containers/inferia-test-dep/json":
			http.NotFound(w, r)
		case path == "/containers/create":
			if configJSON != nil {
				t.Error("duplicate model creation")
			}
			if err := json.NewDecoder(r.Body).Decode(&configJSON); err != nil {
				t.Error(err)
			}
			io.WriteString(w, `{"Id":"model-id"}`)
		case path == "/containers/model-id/start":
			starts++
			running = true
			w.WriteHeader(http.StatusNoContent)
		case path == "/containers/json":
			io.WriteString(w, `[{"Id":"model-id"}]`)
		case path == "/containers/model-id/json":
			status := "exited"
			if running {
				status = "running"
			}
			json.NewEncoder(w).Encode(map[string]any{
				"Id": "model-id", "Name": "/inferia-test-dep", "Config": configJSON, "HostConfig": configJSON["HostConfig"],
				"State": map[string]any{"Running": running, "Status": status},
			})
		default:
			t.Errorf("unexpected Docker API request %s %s", r.Method, r.URL)
			http.NotFound(w, r)
		}
	}))
	defer daemon.Close()
	client, err := dockerclient.NewEngine(daemon.URL)
	if err != nil {
		t.Fatal(err)
	}
	defer client.(dockerclient.RawAccessor).Raw().Close()
	ctx := t.Context()
	cfg := runtime.Config{WorkerID: "pool/worker", Docker: client, Network: "models", LocalImagesOnly: true, ReadinessTimeout: time.Second}
	plan := recipes.Plan{Recipe: "vllm", Image: "test:local", ContainerName: "inferia-test-dep", ContainerPort: 8000,
		HostPort: model.Listener.Addr().(*net.TCPAddr).Port, ReadyPath: "/health"}
	if _, err := runtime.New(cfg).LoadModel(ctx, "dep", plan); err != nil {
		t.Fatal(err)
	}
	mu.Lock()
	running = false // the host rebooted and the engine stopped
	mu.Unlock()

	rt := runtime.New(cfg)
	if err := rt.Discover(ctx); err != nil {
		t.Fatal(err)
	}
	app := newHTTPApp(&config.Config{InferenceToken: "worker-test"}, client, rt, nil)
	check := func(want int) {
		t.Helper()
		req := httptest.NewRequest(http.MethodGet, "/v1/models", nil)
		req.Header.Set("X-Inferia-Deployment-Id", "dep")
		req.Header.Set("Authorization", "Bearer worker-test")
		resp, err := app.Test(req, 3000)
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		body, err := io.ReadAll(resp.Body)
		if err != nil || resp.StatusCode != want || (want == 200 && !strings.Contains(string(body), "test-model")) {
			t.Fatalf("status=%d body=%q err=%v", resp.StatusCode, body, err)
		}
	}
	check(503)
	rt.Reconcile(ctx, map[string]string{"dep": "RUNNING"})
	for deadline := time.Now().Add(3 * time.Second); rt.StatusOf("dep") != runtime.StateRunning && time.Now().Before(deadline); {
		time.Sleep(time.Millisecond)
	}
	check(200)
	mu.Lock()
	defer mu.Unlock()
	if starts != 2 {
		t.Fatalf("expected initial start and one restart, got %d", starts)
	}
}
