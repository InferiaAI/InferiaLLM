// Package inference exposes the worker's HTTP proxy for /v1/* requests.
// Incoming auth has already been checked by the auth middleware; this layer
// resolves the target deployment and forwards (streaming-aware) to the local
// model container.
package inference

import (
	"io"
	"net"
	"net/http"
	"strings"
	"sync"
	"time"

	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/metrics"
	"github.com/gofiber/fiber/v2"
)

// EndpointResolver returns the base URL of the local model container for a
// deployment, or "" if not loaded. Implemented by *runtime.Runtime.
type EndpointResolver interface {
	EndpointURL(deploymentID string) string
	DeploymentInfo(deploymentID string) (recipe, model, phase string, pullDur, startDur time.Duration, ok bool)
}

// Config wires up the proxy.
type Config struct {
	Runtime  EndpointResolver
	Resolver PathResolver
	Metrics  *metrics.Collector
}

// PathResolver decides which deployment a request targets. If Resolver is set
// it wins; otherwise the named Header is consulted; otherwise "".
type PathResolver struct {
	Header   string
	Resolver func(*fiber.Ctx) string
}

// Resolve picks the deployment id for the current request.
func (p PathResolver) Resolve(c *fiber.Ctx) string {
	if p.Resolver != nil {
		return p.Resolver(c)
	}
	if p.Header != "" {
		return c.Get(p.Header)
	}
	return ""
}

// httpClient is the upstream client. A bare *http.Client is sufficient — we
// stream the response body verbatim. Long timeout because LLM generations can
// take minutes.
var httpClient = &http.Client{
	Timeout:       30 * time.Minute,
	CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	Transport: &http.Transport{
		DialContext: (&net.Dialer{
			Timeout:   10 * time.Second,
			KeepAlive: 30 * time.Second,
		}).DialContext,
		// Don't buffer streaming bodies; flush as bytes arrive.
		DisableCompression:    true,
		MaxIdleConns:          256,
		MaxIdleConnsPerHost:   64,
		IdleConnTimeout:       90 * time.Second,
		TLSHandshakeTimeout:   10 * time.Second,
		ResponseHeaderTimeout: 0, // unlimited; some LLMs are slow to first token
	},
}

// NewProxy returns a Fiber handler that forwards /v1/* to the resolved
// endpoint. Other paths pass through untouched (so /healthz, /metrics, etc.
// remain locally served).
func NewProxy(cfg Config) fiber.Handler {
	return func(c *fiber.Ctx) error {
		if !strings.HasPrefix(c.Path(), "/v1/") {
			return c.Next()
		}
		deploymentID := cfg.Resolver.Resolve(c)
		base := ""
		if deploymentID != "" {
			base = cfg.Runtime.EndpointURL(deploymentID)
		}
		if base == "" {
			c.Set("Retry-After", "5")
			return c.Status(fiber.StatusServiceUnavailable).SendString("deployment not loaded")
		}

		// Build upstream URL.
		path := c.Path()
		// Preserve the authenticated /v1 surface. Only the private hop to
		// legacy diffusion containers needs their extra video prefix.
		video := strings.HasPrefix(path, "/v1/videos/")
		var recipe, model string
		if cfg.Metrics != nil || video {
			recipe, model, _, _, _, _ = cfg.Runtime.DeploymentInfo(deploymentID)
		}
		if video && recipe == "inferia-diffusion" {
			path = "/generate" + path
		}
		query := string(c.Request().URI().QueryString())
		url := strings.TrimRight(base, "/") + path
		if query != "" {
			url += "?" + query
		}

		// Build upstream request, copying method, body, and headers.
		body := c.Body()
		upstreamReq, err := http.NewRequestWithContext(c.UserContext(), c.Method(), url, strings.NewReader(string(body)))
		if err != nil {
			return c.Status(fiber.StatusBadGateway).SendString(err.Error())
		}
		c.Request().Header.VisitAll(func(k, v []byte) {
			key := string(k)
			// The pool credential authenticates the worker only.
			if isHopByHop(key) || strings.EqualFold(key, "Authorization") ||
				strings.EqualFold(key, "Cookie") || strings.EqualFold(key, "X-API-Key") {
				return
			}
			upstreamReq.Header.Add(key, string(v))
		})

		// Fiber returns from the handler before it streams the body.
		// Count the request until the upstream body closes, including SSE.
		var finish func()
		if cfg.Metrics != nil {
			complete := cfg.Metrics.BeginRequest(deploymentID, recipe, model)
			start := time.Now()
			finish = sync.OnceFunc(func() { complete(time.Since(start).Milliseconds()) })
		}
		resp, err := httpClient.Do(upstreamReq)
		if err != nil {
			if finish != nil {
				finish()
			}
			return c.Status(fiber.StatusBadGateway).SendString("model unavailable")
		}

		// Copy status + headers (excluding hop-by-hop).
		for k, vs := range resp.Header {
			if isHopByHop(k) {
				continue
			}
			for _, v := range vs {
				c.Response().Header.Add(k, v)
			}
		}
		c.Status(resp.StatusCode)

		// Streaming write: Fiber/fasthttp uses SetBodyStream to forward chunks
		// without buffering the whole response.
		c.Context().SetBodyStream(&streamReader{r: resp.Body, finish: finish}, -1)
		return nil
	}
}

// streamReader forwards reads from the upstream body. fasthttp will call
// Close() once it finishes streaming, so we don't close on intermediate errors.
type streamReader struct {
	r      io.ReadCloser
	finish func()
}

func (s *streamReader) Read(p []byte) (int, error) { return s.r.Read(p) }
func (s *streamReader) Close() error {
	if s.finish != nil {
		defer s.finish()
	}
	return s.r.Close()
}

var hopByHop = map[string]struct{}{
	"connection":          {},
	"keep-alive":          {},
	"proxy-authenticate":  {},
	"proxy-authorization": {},
	"te":                  {},
	"trailers":            {},
	"transfer-encoding":   {},
	"upgrade":             {},
}

func isHopByHop(h string) bool {
	_, ok := hopByHop[strings.ToLower(h)]
	return ok
}
