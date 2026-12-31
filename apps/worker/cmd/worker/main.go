// Command worker is the inferia-worker entry point. It:
//  1. Loads config from env vars.
//  2. Opens/creates the persisted token store; bootstraps if no token yet.
//  3. Starts the Fiber HTTP server (auth → proxy → healthz).
//  4. Starts the control-channel WS client (heartbeat + command dispatch).
//  5. Blocks on SIGINT/SIGTERM, then shuts down.
package main

import (
	"context"
	"fmt"
	"log"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/gofiber/fiber/v2"

	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/admin"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/auth"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/cloudenv"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/config"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/control"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/dispatcher"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/healthz"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/inference"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/metrics"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/runtime"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/runtime/dockerclient"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/runtime/recipes"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/shellbridge"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/telemetry"
)

func newHTTPApp(cfg *config.Config, docker dockerclient.Client, rt *runtime.Runtime) *fiber.App {
	app := fiber.New(fiber.Config{
		DisableStartupMessage: true,
		CaseSensitive:         true, // match the /v1/ token middleware
		ReadTimeout:           30 * time.Second,
		WriteTimeout:          0, // streaming responses can take minutes
		IdleTimeout:           120 * time.Second,
		BodyLimit:             64 * 1024 * 1024, // 64 MiB cap
	})
	app.Use(auth.NewInferenceTokenMiddleware(cfg.InferenceToken))

	// Direct routes trust only the pool's inference token. Reserve both paths
	// before the generic proxy so disabled routes never reach model containers.
	if raw, ok := docker.(dockerclient.RawAccessor); ok && cfg.DirectAdminWS {
		admin.Register(app, raw.Raw(), rt)
		log.Printf("WARNING: ENABLE_DIRECT_ADMIN_WS grants direct logs and shell access to pool token holders")
	} else {
		for _, path := range []string{"/v1/logs", "/v1/shell"} {
			app.All(path, func(c *fiber.Ctx) error { return fiber.ErrNotFound })
		}
	}
	return app
}

func main() {
	// Pre-set TOKEN_FILE_PRESENT so config validation accepts a missing
	// BOOTSTRAP_TOKEN when the persisted token already exists.
	tokenPath := os.Getenv("TOKEN_FILE")
	if tokenPath == "" {
		tokenPath = "/var/lib/inferia-worker/token"
	}
	if auth.FilePresent(tokenPath) {
		_ = os.Setenv("TOKEN_FILE_PRESENT", "true")
	}

	cfg, err := config.Load()
	if err != nil {
		log.Fatalf("config: %v", err)
	}

	tokens, err := auth.NewTokenStore(cfg.TokenFile)
	if err != nil {
		log.Fatalf("token store: %v", err)
	}

	docker, err := dockerclient.NewEngine(cfg.DockerHost)
	if err != nil {
		log.Fatalf("docker engine: %v", err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if err := docker.Ping(ctx); err != nil {
		log.Fatalf("docker ping: %v (is /var/run/docker.sock mounted?)", err)
	}

	rt := runtime.New(runtime.Config{
		Docker:                docker,
		Network:               cfg.ModelsNetwork,
		LocalImagesOnly:       cfg.LocalImagesOnly,
		PullTimeout:           time.Duration(cfg.PullTimeoutSeconds) * time.Second,
		ReadinessTimeout:      time.Duration(cfg.ReadinessTimeoutSeconds) * time.Second,
		ReadinessPollInterval: 500 * time.Millisecond,
	})
	if err := rt.EnsureNetwork(ctx); err != nil {
		log.Fatalf("ensure docker network: %v", err)
	}

	runtimeInfo := cloudenv.Detect()
	log.Printf("cloudenv: kind=%s instance=%s region=%s az=%s",
		runtimeInfo.Kind, runtimeInfo.InstanceID, runtimeInfo.Region, runtimeInfo.AvailabilityZone)

	gpus, _ := telemetry.ReadGPU()
	mem, _ := telemetry.ReadMemory()

	// Bootstrap if no token persisted.
	if tokens.Get() == "" {
		log.Printf("registering with control plane at %s", cfg.ControlPlaneURL)
		b := &control.Bootstrapper{
			ControlPlaneURL: cfg.ControlPlaneURL,
			BootstrapToken:  cfg.BootstrapToken,
		}
		cpu, _ := telemetry.ReadCPU()
		gpuModels := []string{}
		for _, g := range gpus {
			gpuModels = append(gpuModels, g.Name)
		}
		// The control plane's inventory upsert reads `cpu`, `memory_gb`, and
		// `gpu` keys (see inventory_repo._upsert_worker_impl). MemInfo.Total
		// is in bytes; convert to whole GiB (round down).
		memGB := mem.Total / (1024 * 1024 * 1024)
		alloc := map[string]string{
			"cpu":        fmt.Sprintf("%d", cpu.Cores),
			"memory_gb":  fmt.Sprintf("%d", memGB),
			"gpu":        fmt.Sprintf("%d", len(gpus)),
			"gpu_models": strings.Join(gpuModels, "|"),
		}
		// Device-file detection on distroless can count GPUs but may only
		// report a generic model name. Operators can correct the inventory.
		if v := strings.TrimSpace(os.Getenv("ALLOCATABLE_GPU_OVERRIDE")); v != "" {
			alloc["gpu"] = v
		}
		if v := strings.TrimSpace(os.Getenv("ALLOCATABLE_GPU_MODELS_OVERRIDE")); v != "" {
			alloc["gpu_models"] = v
		}
		resp, err := b.Register(ctx, control.BuildRegisterRequest(control.BuildRegisterInput{
			NodeName:       cfg.NodeName,
			PoolID:         cfg.PoolID,
			AdvertiseURL:   cfg.WorkerAdvertiseURL,
			Allocatable:    alloc,
			Runtime:        runtimeInfo,
			BootstrapToken: cfg.BootstrapToken,
		}))
		if err != nil {
			log.Fatalf("bootstrap: %v", err)
		}
		if err := tokens.Set(resp.WorkerJWT); err != nil {
			log.Fatalf("persist token: %v", err)
		}
		log.Printf("registered as node_id=%s", resp.NodeID)
	}

	mc := metrics.NewCollector()

	app := newHTTPApp(cfg, docker, rt)

	// Dashboard operations use the separate authenticated control channel.
	if raw, ok := docker.(dockerclient.RawAccessor); ok {
		shellbridge.SetDockerClient(raw.Raw(), rt)
		shellbridge.SetDockerLogsBackend(raw.Raw(), rt)
		// Host-shell mode: untargeted ShellOpen frames (empty deployment_id
		// and empty container_id) land here. Implemented as a privileged
		// sidecar + nsenter so the operator gets a real shell on the EC2
		// host rather than docker-exec'ing into the distroless worker
		// container.
		shellbridge.SetHostShellBackend(raw.Raw())
	} else {
		log.Printf("admin endpoints: docker client does not expose Raw(); logs/shell tabs disabled")
	}

	app.Use(inference.NewProxy(inference.Config{
		Runtime: rt,
		Resolver: inference.PathResolver{
			Header: "X-Inferia-Deployment-Id",
		},
		Metrics: mc,
	}))

	// Control channel dispatcher.
	gpuName := ""
	var gpuMemMiB uint64
	if len(gpus) > 0 {
		gpuName = gpus[0].Name
		gpuMemMiB = gpus[0].MemoryTotalMiB
	}
	disp := dispatcher.NewDispatcher(
		&runtimeAdapter{r: rt},
		&hostTelemetry{},
		mc,
		gpuName,
		gpuMemMiB,
	)

	ch := &control.Channel{
		ChannelURL: toWS(cfg.ControlPlaneURL) + "/v1/workers/channel",
		Token: func() string {
			return tokens.Get()
		},
		HeartbeatInterval: time.Duration(cfg.HeartbeatIntervalSeconds) * time.Second,
		Dispatcher:        disp,
		DedupTTL:          5 * time.Minute,
	}
	ch.Runtime = runtimeInfo
	healthz.Register(app, ch.IsReady)

	// Start background vLLM metrics scraper.
	disp.StartScraper(ctx, 15*time.Second)

	// Run Fiber + control channel until signal.
	var wg sync.WaitGroup
	sigs := make(chan os.Signal, 1)
	signal.Notify(sigs, syscall.SIGINT, syscall.SIGTERM)

	wg.Add(1)
	go func() {
		defer wg.Done()
		log.Printf("listening on %s", cfg.WorkerListenAddr)
		if err := app.Listen(cfg.WorkerListenAddr); err != nil && err != http.ErrServerClosed {
			log.Printf("fiber: %v", err)
			cancel()
		}
	}()

	wg.Add(1)
	go func() {
		defer wg.Done()
		log.Printf("connecting to control channel at %s", ch.ChannelURL)
		_ = ch.Run(ctx)
	}()

	<-sigs
	log.Println("shutdown requested")
	cancel()
	// Let open proxy streams finish within the worker's 120 s container grace.
	if err := app.ShutdownWithTimeout(110 * time.Second); err != nil {
		log.Printf("worker proxy shutdown: %v", err)
	}
	wg.Wait()
	log.Println("bye")
}

// runtimeAdapter narrows *runtime.Runtime to the dispatcher.Runtime interface.
type runtimeAdapter struct{ r *runtime.Runtime }

func (a *runtimeAdapter) LoadModel(ctx context.Context, id string, plan recipes.Plan) (*runtime.LoadResult, error) {
	res, err := a.r.LoadModel(ctx, id, plan)
	if err != nil {
		return nil, err
	}
	return &runtime.LoadResult{EndpointURL: res.EndpointURL}, nil
}
func (a *runtimeAdapter) UnloadModel(ctx context.Context, id string) error {
	return a.r.UnloadModel(ctx, id)
}
func (a *runtimeAdapter) LoadedDeployments() []string { return a.r.LoadedDeployments() }
func (a *runtimeAdapter) DeploymentInfo(deploymentID string) (recipe, model, phase string, pullDur, startDur time.Duration, ok bool) {
	return a.r.DeploymentInfo(deploymentID)
}
func (a *runtimeAdapter) EndpointURL(deploymentID string) string {
	return a.r.EndpointURL(deploymentID)
}

// hostTelemetry reads CPU/memory/GPU/net/disk from the host. It is stateful:
// network and disk are cumulative counters, so it remembers the previous
// sample to derive per-second rates on each heartbeat.
type hostTelemetry struct {
	mu       sync.Mutex
	prevNet  telemetry.NetCounters
	prevDisk telemetry.DiskCounters
	prevTS   time.Time
	haveBase bool
}

func (h *hostTelemetry) Read() (map[string]string, *control.MetricsSample) {
	cpu, _ := telemetry.ReadCPU()
	mem, _ := telemetry.ReadMemory()
	gpus, _ := telemetry.ReadGPU()

	used := map[string]string{
		"cpu_pct":  fmt.Sprintf("%.2f", cpu.UsedPercent),
		"mem_used": fmt.Sprintf("%d", mem.Used),
		"gpu":      fmt.Sprintf("%d", len(gpus)),
	}

	netc, _ := telemetry.ReadNet()
	diskc, _ := telemetry.ReadDisk()
	now := time.Now()

	h.mu.Lock()
	var netRx, netTx, dRead, dWrite float64
	if h.haveBase {
		dt := now.Sub(h.prevTS).Seconds()
		netRx = telemetry.DeriveRate(netc.RxBytes, h.prevNet.RxBytes, dt)
		netTx = telemetry.DeriveRate(netc.TxBytes, h.prevNet.TxBytes, dt)
		dRead = telemetry.DeriveRate(diskc.ReadBytes, h.prevDisk.ReadBytes, dt)
		dWrite = telemetry.DeriveRate(diskc.WriteBytes, h.prevDisk.WriteBytes, dt)
	}
	h.prevNet, h.prevDisk, h.prevTS, h.haveBase = netc, diskc, now, true
	h.mu.Unlock()

	gpuSamples := make([]control.GPUSample, 0, len(gpus))
	for i, g := range gpus {
		gpuSamples = append(gpuSamples, control.GPUSample{
			Index:       i,
			Name:        g.Name,
			UtilPct:     g.UtilPct,
			MemUsedMiB:  g.MemoryUsedMiB,
			MemTotalMiB: g.MemoryTotalMiB,
		})
	}

	sample := &control.MetricsSample{
		TS:            now.UTC().Format(time.RFC3339Nano),
		CPUPct:        cpu.UsedPercent,
		MemUsedBytes:  mem.Used,
		MemTotalBytes: mem.Total,
		NetRxBps:      netRx,
		NetTxBps:      netTx,
		DiskReadBps:   dRead,
		DiskWriteBps:  dWrite,
		GPUs:          gpuSamples,
	}
	return used, sample
}

// toWS rewrites http(s):// to ws(s):// preserving the rest of the URL.
func toWS(u string) string {
	switch {
	case strings.HasPrefix(u, "https://"):
		return "wss://" + u[len("https://"):]
	case strings.HasPrefix(u, "http://"):
		return "ws://" + u[len("http://"):]
	default:
		return u
	}
}
