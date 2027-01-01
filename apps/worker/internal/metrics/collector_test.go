package metrics

import (
	"io"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
)

func TestLatencyWindowWrapsAndReportsMedianAndP95(t *testing.T) {
	var window latencyWindow
	for i := 1; i <= 2100; i++ {
		window.Observe(int64(i))
	}
	if p50, p95 := window.Snapshot(); p50 != 1600 || p95 != 2050 {
		t.Fatalf("last 1000 observations: got p50=%d p95=%d", p50, p95)
	}
}

func TestVLLMLabelledSamplesAndScrapeFailure(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/metrics" {
			http.Error(w, "failed", http.StatusServiceUnavailable)
			return
		}
		io.WriteString(w, `# TYPE vllm:num_requests_running gauge
vllm:num_requests_running{engine="0",model_name="example model"} 2.0
vllm:num_requests_running{engine="1"} 3.0
vllm:request_success_total{finished_reason="length"} 5.4e+03
vllm:request_success_total{finished_reason="stop"} 7
vllm:kv_cache_usage_perc{engine="0"} 0.7
vllm:kv_cache_usage_perc{engine="1"} 0.4
vllm:prefix_cache_hits_total{engine="1"} 65
vllm:time_to_first_token_seconds_sum{engine="1"} 0.0012
vllm:time_to_first_token_seconds_count{engine="1"} 8
vllm:num_requests_waiting NaN
vllm:unbounded_unknown_metric 91
`)
	}))
	defer server.Close()
	c := NewCollector()
	// No inference traffic yet. The engine still reports scheduler load.
	if err := c.ScrapeVLLM("dep", server.URL); err != nil {
		t.Fatal(err)
	}
	m := c.GetVLLMMetrics("dep")
	if m["vllm:num_requests_running"] != 5 || m["vllm:request_success_total"] != 5407 ||
		m["vllm:kv_cache_usage_perc"] != 0.7 || m["vllm:prefix_cache_hits_total"] != 65 ||
		m["vllm:time_to_first_token_seconds_sum"] != 0.0012 || m["vllm:time_to_first_token_seconds_count"] != 8 || len(m) != 6 {
		t.Fatalf("unexpected samples: %v", m)
	}
	if err := c.ScrapeVLLM("dep", server.URL+"/fail"); err == nil || len(c.GetVLLMMetrics("dep")) != 0 {
		t.Fatal("failed scrape retained stale metrics")
	}
}

func TestConcurrentMetricsAndHeartbeats(t *testing.T) {
	c := NewCollector()
	var wg sync.WaitGroup
	for range 16 {
		wg.Go(func() {
			for range 1000 {
				finish := c.BeginRequest("d", "vllm", "model")
				finish(82)
			}
		})
	}
	for range 100 {
		_ = c.Snapshot(nil)
	}
	wg.Wait()
	got := c.Snapshot(nil)[0]
	if got.RequestsTotal != 16000 || got.ActiveRequests != 0 || got.RequestLatencyP50Ms != 82 {
		t.Fatalf("unexpected metrics: %+v", got)
	}
}
