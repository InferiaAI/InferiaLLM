package metrics

import (
	"slices"
	"sync"
)

// latencyWindow retains the most recent observations. Recording is O(1).
// Compute nearest-rank percentiles on a copy at heartbeat time so long
// requests aren't truncated at a fixed latency bucket.
type latencyWindow struct {
	mu          sync.Mutex
	values      [1000]int64
	head, count int
}

func (w *latencyWindow) Observe(ms int64) {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.values[w.head] = ms
	w.head = (w.head + 1) % len(w.values)
	w.count = min(w.count+1, len(w.values))
}

func (w *latencyWindow) Snapshot() (p50, p95 int64) {
	w.mu.Lock()
	values := slices.Clone(w.values[:w.count])
	w.mu.Unlock()
	n := len(values)
	if n == 0 {
		return 0, 0
	}
	slices.Sort(values)
	return values[(n*50-1)/100], values[(n*95-1)/100]
}
