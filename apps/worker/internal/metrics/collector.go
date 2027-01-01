package metrics

import (
	"bufio"
	"fmt"
	"io"
	"maps"
	"math"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/control"
)

type deploymentBucket struct {
	requestsTotal    atomic.Int64
	activeRequests   atomic.Int64
	latencyHistogram latencyWindow

	recipe string
	model  string

	// vLLM specific scrape data
	vllmMetrics map[string]float64
}

type Collector struct {
	mu          sync.RWMutex
	deployments map[string]*deploymentBucket
}

func NewCollector() *Collector {
	return &Collector{
		deployments: make(map[string]*deploymentBucket),
	}
}

func (c *Collector) getBucket(id string, recipe, model string) *deploymentBucket {
	c.mu.RLock()
	b := c.deployments[id]
	if b != nil && (recipe == "" || b.recipe == recipe) && (model == "" || b.model == model) {
		c.mu.RUnlock()
		return b
	}
	c.mu.RUnlock()

	c.mu.Lock()
	defer c.mu.Unlock()
	b = c.deployments[id]
	if b == nil {
		b = &deploymentBucket{}
		c.deployments[strings.Clone(id)] = b // Fiber reuses header storage after the handler returns.
	}
	if recipe != "" {
		b.recipe = recipe
	}
	if model != "" {
		b.model = model
	}
	return b
}

// BeginRequest ties the stream to the original bucket. A late close after
// unload must not recreate an old deployment or change a new one's counters.
func (c *Collector) BeginRequest(id, recipe, model string) func(int64) {
	b := c.getBucket(id, recipe, model)
	b.activeRequests.Add(1)
	return func(latencyMs int64) {
		b.requestsTotal.Add(1)
		b.latencyHistogram.Observe(latencyMs)
		b.activeRequests.Add(-1)
	}
}

func (c *Collector) RemoveDeployment(id string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	delete(c.deployments, id)
}

var scrapeClient = &http.Client{
	Timeout:       3 * time.Second,
	CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
}

// vLLM exposes multiple labelled samples per engine. Keep only bounded,
// additive series, plus the busiest engine's KV cache utilization.
var engineSample = regexp.MustCompile(`^(vllm:\w+)(?:\{.*\})?\s+(\S+)`)

func trackedSeries(key string) bool {
	switch key {
	case "vllm:num_requests_running", "vllm:num_requests_waiting", "vllm:kv_cache_usage_perc",
		"vllm:request_success_total", "vllm:num_preemptions_total",
		"vllm:prompt_tokens_total", "vllm:generation_tokens_total",
		"vllm:prefix_cache_hits_total", "vllm:prefix_cache_queries_total",
		"vllm:time_to_first_token_seconds_sum", "vllm:time_to_first_token_seconds_count",
		"vllm:inter_token_latency_seconds_sum", "vllm:inter_token_latency_seconds_count",
		"vllm:request_queue_time_seconds_sum", "vllm:request_queue_time_seconds_count":
		return true
	}
	return false
}

func (c *Collector) ScrapeVLLM(id string, url string) error {
	b := c.getBucket(id, "", "")
	c.mu.RLock()
	recipe := b.recipe
	c.mu.RUnlock()
	if recipe != "" && recipe != "vllm" {
		return nil
	}
	samples, err := readVLLM(url)
	c.mu.Lock()
	b.vllmMetrics = samples // Replace atomically, including on scrape failure.
	c.mu.Unlock()
	return err
}

func readVLLM(url string) (map[string]float64, error) {
	resp, err := scrapeClient.Get(url + "/metrics")
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("engine metrics: %s", resp.Status)
	}
	body := &io.LimitedReader{R: resp.Body, N: 4 << 20}
	scanner := bufio.NewScanner(body)
	values := make(map[string]float64)
	for scanner.Scan() {
		m := engineSample.FindSubmatch(scanner.Bytes())
		if m == nil || !trackedSeries(string(m[1])) {
			continue
		}
		key := string(m[1])
		value, err := strconv.ParseFloat(string(m[2]), 64)
		if err != nil || math.IsNaN(value) || math.IsInf(value, 0) || value < 0 {
			continue
		}
		if key == "vllm:kv_cache_usage_perc" {
			values[key] = max(values[key], value)
		} else if total := values[key] + value; !math.IsInf(total, 0) {
			values[key] = total
		}
	}
	if err := scanner.Err(); err != nil {
		return nil, err
	}
	if body.N == 0 {
		return nil, fmt.Errorf("engine metrics exceed 4 MiB")
	}
	return values, nil
}

func (c *Collector) GetVLLMMetrics(id string) map[string]float64 {
	c.mu.RLock()
	defer c.mu.RUnlock()
	if b, ok := c.deployments[id]; ok {
		return maps.Clone(b.vllmMetrics)
	}
	return nil
}

// RuntimeInfo is a map payload helper to pass states from runtime to the metrics collector.
type RuntimeInfo struct {
	Recipe, Model, Phase string
	PullDur, StartDur    time.Duration
}

func (c *Collector) Snapshot(runtimeInfo map[string]RuntimeInfo) []control.DeploymentMetric {
	c.mu.Lock()
	defer c.mu.Unlock()

	var results []control.DeploymentMetric
	for id, b := range c.deployments {
		info, ok := runtimeInfo[id]
		if runtimeInfo != nil && !ok {
			delete(c.deployments, id)
			continue
		}
		p50, p95 := b.latencyHistogram.Snapshot()
		recipe, model, phase := b.recipe, b.model, "unknown"
		var pullDur, startDur int64

		if ok {
			recipe = info.Recipe
			model = info.Model
			phase = info.Phase
			pullDur = info.PullDur.Milliseconds()
			startDur = info.StartDur.Milliseconds()
		}

		results = append(results, control.DeploymentMetric{
			DeploymentID:        id,
			Recipe:              recipe,
			Model:               model,
			RequestsTotal:       b.requestsTotal.Load(),
			ActiveRequests:      b.activeRequests.Load(),
			RequestLatencyP50Ms: p50,
			RequestLatencyP95Ms: p95,
			PullDurationMs:      pullDur,
			StartDurationMs:     startDur,
			Phase:               phase,
			EngineMetrics:       maps.Clone(b.vllmMetrics),
		})
	}

	return results
}
