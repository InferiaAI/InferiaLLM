package dockerclient

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
)

func TestTrimAfter(t *testing.T) {
	cases := map[string]string{
		"8000/tcp": "8000",
		"8000":     "8000",
		"":         "",
		"/tcp":     "",
		"abc/":     "abc",
	}
	for in, want := range cases {
		if got := trimAfter(in, '/'); got != want {
			t.Errorf("trimAfter(%q)=%q want %q", in, got, want)
		}
	}
}

func TestNewEngine_ReturnsClient(t *testing.T) {
	// Construct with an unreachable host: the constructor only opens an HTTP
	// transport; it does not perform a Ping. We still expect a non-nil Client.
	c, err := NewEngine("tcp://127.0.0.1:1")
	if err != nil {
		t.Fatalf("%v", err)
	}
	if c == nil {
		t.Errorf("expected non-nil client")
	}
}

// Exercise the real SDK against a loopback daemon stub, including negotiation,
// network attachment and the JSON representation of the new typed port map.
func TestEngineLifecycle(t *testing.T) {
	var attached atomic.Bool
	daemon := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		path := strings.TrimPrefix(r.URL.Path, "/v1.43")
		switch {
		case path == "/_ping":
			w.Header().Set("API-Version", "1.43")
		case path == "/networks":
			io.WriteString(w, `[{"Name":"models"}]`)
		case path == "/networks/models/connect":
			attached.Store(true)
		case path == "/containers/create" && r.Method == "POST":
			var req struct {
				StopTimeout int
				HostConfig  struct {
					PortBindings   map[string][]struct{ HostIP, HostPort string }
					DeviceRequests []struct{ DeviceIDs []string }
				}
			}
			if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
				t.Error(err)
			}
			if req.StopTimeout != 105 {
				t.Errorf("unexpected Docker stop timeout %d", req.StopTimeout)
			}
			ports := req.HostConfig.PortBindings["8000/tcp"]
			if len(ports) != 1 || ports[0].HostIP != "127.0.0.1" || ports[0].HostPort != "18000" {
				t.Errorf("unexpected bindings %v", ports)
			}
			devices := req.HostConfig.DeviceRequests
			if len(devices) != 1 || strings.Join(devices[0].DeviceIDs, ",") != "2" {
				t.Errorf("unexpected devices %v", devices)
			}
			io.WriteString(w, `{"Id":"test-engine"}`)
		case path == "/containers/json":
			if r.URL.Query().Get("all") != "1" || !strings.Contains(r.URL.Query().Get("filters"), "inferia.worker=worker") {
				t.Errorf("missing inventory filters: %s", r.URL)
			}
			io.WriteString(w, `[{"Id":"test-engine"}]`)
		case path == "/containers/missing/json":
			w.WriteHeader(http.StatusNotFound)
			io.WriteString(w, `{"message":"not found"}`)
		case path == "/containers/test-engine/json":
			io.WriteString(w, `{"Id":"test-engine","Name":"/test-model","State":{"Running":true,"Status":"running"},
			 "Config":{"Image":"test:local","Labels":{"inferia.managed_by":"inferia-worker","inferia.worker":"worker","inferia.deployment_id":"x"}},
			 "HostConfig":{"PortBindings":{"8000/tcp":[{"HostIp":"127.0.0.1","HostPort":"18000"}]}}}`)
		case strings.HasPrefix(path, "/containers/") && strings.HasSuffix(path, "/json"):
			io.WriteString(w, `{"Id":"worker","NetworkSettings":{"Networks":{}}}`)
		case path == "/containers/test-engine/start" && r.Method == "POST":
			w.WriteHeader(http.StatusNoContent)
		case path == "/containers/test-engine/stop" && r.URL.Query().Get("t") == "8":
			w.WriteHeader(http.StatusNoContent)
		case path == "/containers/test-engine" && r.Method == "DELETE":
			w.WriteHeader(http.StatusNoContent)
		case path == "/containers/missing" && r.Method == "DELETE":
			w.WriteHeader(http.StatusNotFound)
			io.WriteString(w, `{"message":"not found"}`)
		case path == "/images/create":
			io.WriteString(w, `{"error":"pull failed","errorDetail":{"message":"pull failed"}}`)
		case path == "/images/local/test:v1/json":
			io.WriteString(w, `{"Id":"present"}`)
		case path == "/images/missing/json":
			w.WriteHeader(http.StatusNotFound)
			io.WriteString(w, `{"message":"not found"}`)
		case path == "/images/offline/json":
			w.WriteHeader(http.StatusInternalServerError)
			io.WriteString(w, `{"message":"inspect failed"}`)
		default:
			t.Errorf("unexpected daemon request %s %s", r.Method, r.URL)
			w.WriteHeader(http.StatusBadRequest)
		}
	}))
	defer daemon.Close()
	engine, err := NewEngine(daemon.URL)
	if err != nil {
		t.Fatal(err)
	}
	defer engine.(RawAccessor).Raw().Close()
	ctx := t.Context()
	if err := engine.EnsureNetwork(ctx, "models"); err != nil || !attached.Load() {
		t.Fatalf("worker attachment failed: %v", err)
	}
	spec := &ContainerSpec{
		Name: "test-model", Image: "test:local", NetworkName: "models",
		StopTimeoutSeconds: 105,
		PortBinding:        PortBinding{HostIP: "127.0.0.1", HostPort: "18000", ContainerPort: "8000/tcp"},
		GPUDeviceIDs:       []string{"2"}, GPUCapabilities: [][]string{{"gpu"}},
	}
	id, err := engine.Create(ctx, spec)
	if err != nil || id != "test-engine" {
		t.Fatalf("create id=%q err=%v", id, err)
	}
	if err := engine.Start(ctx, id); err != nil {
		t.Fatal(err)
	}
	info, err := engine.Inspect(ctx, id)
	if err != nil || !info.Running || info.Status != "running" || info.ID != id {
		t.Fatalf("inspect=%v err=%v", info, err)
	}
	items, err := engine.ListManaged(ctx, "worker")
	if err != nil || len(items) != 1 || items[0].HostPort != 18000 || items[0].ContainerPort != 8000 || !engine.UsesModelNetwork() {
		t.Fatalf("unexpected inventory: %+v, err=%v", items, err)
	}
	if err := engine.RemoveByName(ctx, id, "other-worker", "x"); err == nil {
		t.Fatal("removed another worker's model")
	}
	if err := engine.Stop(ctx, id, 8); err != nil {
		t.Fatal(err)
	}
	if err := engine.Remove(ctx, id); err != nil {
		t.Fatal(err)
	}
	if err := engine.RemoveByName(ctx, "missing", "worker", "x"); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		image            string
		present, wantErr bool
	}{
		{"local/test:v1", true, false},
		{"missing", false, false},
		{"offline", false, true},
	} {
		present, err := engine.ImageExists(ctx, tc.image)
		if present != tc.present || (err != nil) != tc.wantErr {
			t.Errorf("ImageExists(%q) = (%t, %v)", tc.image, present, err)
		}
	}
	for _, onProgress := range []func(string){nil, func(string) {}} {
		if err := engine.Pull(ctx, "test:local", onProgress); err == nil || !strings.Contains(err.Error(), "pull failed") {
			t.Errorf("expected pull failure, got %v", err)
		}
	}
}
