package control

import (
	"sync"
	"time"
)

// dedup remembers a command's CommandResult for ttl so that a CP retry of the
// same id receives the original outcome rather than executing the action twice.
type dedup struct {
	ttl time.Duration

	mu      sync.Mutex
	entries map[string]*dedupEntry
}

type dedupEntry struct {
	done      chan struct{}
	result    CommandResultBody
	expiresAt time.Time
}

func newDedup(ttl time.Duration) *dedup {
	return &dedup{ttl: ttl, entries: map[string]*dedupEntry{}}
}

// Run returns the cached CommandResult for id (and reports hit=true) if one
// exists in the window. Otherwise it executes fn, caches the result, and
// returns it with hit=false. The empty id is never cached — used by tests
// and for fire-and-forget messages.
func (d *dedup) Run(id string, fn func() CommandResultBody) (CommandResultBody, bool) {
	if id == "" {
		return fn(), false
	}
	d.mu.Lock()
	now := time.Now()
	if e := d.entries[id]; e != nil && (e.expiresAt.IsZero() || now.Before(e.expiresAt)) {
		d.mu.Unlock()
		<-e.done
		return e.result, true
	}
	// Reserve the ID before releasing the mutex. Replays wait for this
	// command, but unrelated loads and unloads can continue concurrently.
	e := &dedupEntry{done: make(chan struct{})}
	d.entries[id] = e
	d.mu.Unlock()

	result := fn()

	d.mu.Lock()
	now = time.Now()
	e.result, e.expiresAt = result, now.Add(d.ttl)
	close(e.done)
	for k, v := range d.entries {
		if !v.expiresAt.IsZero() && now.After(v.expiresAt) {
			delete(d.entries, k)
		}
	}
	d.mu.Unlock()
	return result, false
}
