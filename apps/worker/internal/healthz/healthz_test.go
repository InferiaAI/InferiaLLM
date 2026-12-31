package healthz

import (
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"

	"github.com/gofiber/fiber/v2"
)

func TestProbesFollowConnectionState(t *testing.T) {
	var ready atomic.Bool
	app := fiber.New()
	Register(app, ready.Load)
	check := func(path string, want int) {
		t.Helper()
		resp, err := app.Test(httptest.NewRequest(http.MethodGet, path, nil))
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		if resp.StatusCode != want {
			t.Fatalf("%s status = %d, want %d", path, resp.StatusCode, want)
		}
	}
	for _, state := range []bool{false, true, false, true} {
		ready.Store(state)
		check("/healthz", http.StatusOK)
		if state {
			check("/readyz", http.StatusOK)
		} else {
			check("/readyz", http.StatusServiceUnavailable)
		}
	}
}
