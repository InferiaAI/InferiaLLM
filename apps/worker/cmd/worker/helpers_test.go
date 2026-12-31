package main

import (
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/config"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/inference"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/runtime/dockerclient"
)

func TestDirectAdminAccessRequiresOptInAndPoolAuth(t *testing.T) {
	engine, err := dockerclient.NewEngine("tcp://127.0.0.1:1")
	if err != nil {
		t.Fatal(err)
	}
	defer engine.(dockerclient.RawAccessor).Raw().Close()

	for _, enabled := range []bool{false, true} {
		cfg := &config.Config{InferenceToken: "test-token", DirectAdminWS: enabled}
		app := newHTTPApp(cfg, engine, nil)
		app.Use(inference.NewProxy(inference.Config{}))
		for _, path := range []string{"/v1/logs", "/v1/shell"} {
			for _, authenticated := range []bool{false, true} {
				req := httptest.NewRequest(http.MethodGet, path, nil)
				want := http.StatusUnauthorized
				if authenticated {
					req.Header.Set("Authorization", "Bearer "+cfg.InferenceToken)
					want = http.StatusNotFound
					if enabled {
						want = http.StatusUpgradeRequired
					}
				}
				res, err := app.Test(req)
				if err != nil {
					t.Fatal(err)
				}
				res.Body.Close()
				if res.StatusCode != want {
					t.Errorf("%s enabled=%v authenticated=%v: got %d, want %d", path, enabled, authenticated, res.StatusCode, want)
				}
			}
		}
	}
}

func TestToWS(t *testing.T) {
	cases := map[string]string{
		"https://x.com/path": "wss://x.com/path",
		"https://x.com/api":  "wss://x.com/api",
		"http://x.com":       "ws://x.com",
		"ws://x.com":         "ws://x.com",
		"wss://x.com":        "wss://x.com",
		"":                   "",
		"file:///x":          "file:///x",
	}
	for in, want := range cases {
		if got := toWS(in); got != want {
			t.Errorf("toWS(%q)=%q want %q", in, got, want)
		}
	}
}

func TestHostTelemetry_NeverErrors(t *testing.T) {
	h := &hostTelemetry{}
	used, sample := h.Read()
	if used == nil {
		t.Errorf("expected non-nil map")
	}
	// On any host we should have the three keys, even if their values reflect
	// "no GPU" (gpu=0) or zero CPU.
	for _, k := range []string{"cpu_pct", "mem_used", "gpu"} {
		if _, ok := used[k]; !ok {
			t.Errorf("missing key %q in %v", k, used)
		}
	}
	if sample == nil {
		t.Fatal("first sample should be non-nil")
	}

	// Second read exercises the haveBase==true rate-derivation branch:
	// network and disk byte counters have a baseline now, so DeriveRate is
	// called and the result must be non-negative.
	_, sample2 := h.Read()
	if sample2 == nil {
		t.Fatal("second sample should be non-nil")
	}
	if sample2.NetRxBps < 0 || sample2.NetTxBps < 0 ||
		sample2.DiskReadBps < 0 || sample2.DiskWriteBps < 0 {
		t.Errorf("derived rates must be non-negative: %+v", sample2)
	}
}
