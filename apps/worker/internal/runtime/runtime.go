// Package runtime owns the lifecycle of model containers on a worker host.
// It accepts LoadModel / UnloadModel calls from the control channel, talks to
// the Docker daemon via internal/runtime/dockerclient, and exposes the current
// inference endpoint for the inference proxy.
package runtime

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"sync"
	"time"

	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/runtime/dockerclient"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/runtime/recipes"
)

// LoadResult is returned by LoadModel.
type LoadResult struct {
	EndpointURL string // base URL the inference proxy should route to
}

// Config wires up the Runtime's dependencies.
type Config struct {
	WorkerID              string // stable pool and node identity, never a credential
	Docker                dockerclient.Client
	Network               string
	PullTimeout           time.Duration
	LocalImagesOnly       bool
	ReadinessTimeout      time.Duration
	ReadinessPollInterval time.Duration
	ReadinessProbe        func(url string) bool // injected for tests
	HostPortAllocator     func() (int, error)   // returns next host port; injectable for tests
	AdvertiseHost         string                // e.g. "127.0.0.1" — host portion of EndpointURL
}

// Runtime is the per-worker model lifecycle owner.
type Runtime struct {
	cfg   Config
	ports *PortAllocator

	mu          sync.Mutex
	deployments map[string]*deployment // by deploymentID
}

type deployment struct {
	cancelStartup context.CancelFunc
	pinDigest     string
	containerID   string
	hostPort      int
	endpointURL   string
	state         State
	plan          recipes.Plan

	// prog buffers lifecycle/pull-progress lines surfaced as logs before the
	// container exists. Always non-nil for a registered deployment.
	prog *progressLog

	// init guards a single concurrent LoadModel for the same id.
	init sync.Mutex

	enteredAt map[State]time.Time
}

// New constructs a Runtime. Sensible defaults applied for missing optional fields.
func New(cfg Config) *Runtime {
	if cfg.ReadinessProbe == nil {
		cfg.ReadinessProbe = httpProbe
	}
	if cfg.ReadinessPollInterval == 0 {
		cfg.ReadinessPollInterval = 500 * time.Millisecond
	}
	if cfg.ReadinessTimeout == 0 {
		cfg.ReadinessTimeout = 180 * time.Second
	}
	if cfg.PullTimeout == 0 {
		// Matches config.defaultPullTimeout: large vLLM images (~35 GB
		// uncompressed) need well over 10 min to pull+extract on gp3.
		cfg.PullTimeout = 1800 * time.Second
	}
	var ports *PortAllocator
	if cfg.HostPortAllocator == nil {
		ports = NewPortAllocator(19000, 19999)
		cfg.HostPortAllocator = ports.Next
	}
	if cfg.AdvertiseHost == "" {
		cfg.AdvertiseHost = "127.0.0.1"
	}
	return &Runtime{
		cfg:         cfg,
		ports:       ports,
		deployments: map[string]*deployment{},
	}
}

// DeploymentInfo returns a summary of a deployment's metadata and timing.
func (r *Runtime) DeploymentInfo(deploymentID string) (recipe, model, phase string, pullDur, startDur time.Duration, ok bool) {
	r.mu.Lock()
	defer r.mu.Unlock()
	d, ok := r.deployments[deploymentID]
	if !ok {
		return "", "", "", 0, 0, false
	}

	recipe = d.plan.Recipe
	model = ""
	if d.plan.Env != nil {
		model = d.plan.Env["INFERIA_OLLAMA_MODEL"]
	}

	phase = fmt.Sprintf("%v", d.state)

	if t1, ok1 := d.enteredAt[StatePulling]; ok1 {
		if t2, ok2 := d.enteredAt[StateStarting]; ok2 {
			pullDur = t2.Sub(t1)
		}
	}
	if t2, ok2 := d.enteredAt[StateStarting]; ok2 {
		if t3, ok3 := d.enteredAt[StateRunning]; ok3 {
			startDur = t3.Sub(t2)
		}
	}

	return recipe, model, phase, pullDur, startDur, true
}

// Ping checks docker reachability.
func (r *Runtime) Ping(ctx context.Context) error { return r.cfg.Docker.Ping(ctx) }

// EnsureNetwork creates the inferia-models bridge network if missing.
func (r *Runtime) EnsureNetwork(ctx context.Context) error {
	return r.cfg.Docker.EnsureNetwork(ctx, r.cfg.Network)
}

// LoadedDeployments returns the ids currently in the running state.
func (r *Runtime) LoadedDeployments() []string {
	r.mu.Lock()
	defer r.mu.Unlock()
	out := make([]string, 0, len(r.deployments))
	for id, d := range r.deployments {
		if d.state == StateRunning {
			out = append(out, id)
		}
	}
	return out
}

// StatusOf returns the current state of a deployment, or StateAbsent.
func (r *Runtime) StatusOf(deploymentID string) State {
	r.mu.Lock()
	defer r.mu.Unlock()
	d, ok := r.deployments[deploymentID]
	if !ok {
		return StateAbsent
	}
	return d.state
}

// EndpointURL stops admitting new proxy requests as soon as an unload begins.
func (r *Runtime) EndpointURL(deploymentID string) string {
	r.mu.Lock()
	defer r.mu.Unlock()
	d, ok := r.deployments[deploymentID]
	if !ok || d.state != StateRunning {
		return ""
	}
	return d.endpointURL
}

// ContainerForDeployment returns the docker container ID currently running
// the given deployment, or "" if no such container exists. Used by the
// admin logs / shell endpoints to target the right container.
func (r *Runtime) ContainerForDeployment(deploymentID string) string {
	r.mu.Lock()
	defer r.mu.Unlock()
	d, ok := r.deployments[deploymentID]
	if !ok || d.state == StatePending {
		return ""
	}
	return d.containerID
}

// LoadModel pulls the image, runs the container, and waits for readiness.
// Idempotent: a duplicate call for the same deploymentID either waits for the
// first to finish and returns its result, or — if already running — returns
// immediately. A different pinned artifact requires an explicit stop first.
func (r *Runtime) LoadModel(ctx context.Context, deploymentID string, plan recipes.Plan) (*LoadResult, error) {
	d := r.getOrCreate(deploymentID)
	d.init.Lock()
	defer d.init.Unlock()

	// Re-check state under the per-deployment lock.
	if !r.current(deploymentID, d) || r.StatusOf(deploymentID) == StateStopping {
		return nil, errors.New("deployment has been stopped")
	}
	if d.containerID != "" {
		if plan.Image != d.plan.Image {
			return nil, fmt.Errorf("deployment has a different engine image; stop it before changing the image")
		}
		if pinDigest(plan.PinnedModel) != d.pinDigest {
			return nil, fmt.Errorf("deployment has a different model revision; stop it before changing the pin")
		}
		if r.StatusOf(deploymentID) != StateRunning {
			// The controller is replaying an interrupted deployment. Use the
			// original Docker binding and complete any engine-specific setup.
			if err := r.resume(ctx, deploymentID, d, &plan); err != nil {
				return nil, err
			}
		}
		return &LoadResult{EndpointURL: r.EndpointURL(deploymentID)}, nil
	}

	ctx, finish := r.startupContext(ctx, d)
	defer finish()
	if err := ctx.Err(); err != nil {
		r.drop(deploymentID)
		return nil, err
	}

	// Allocate host port. Use the recipe's HostPort if provided; otherwise the allocator.
	hostPort := plan.HostPort
	if hostPort == 0 {
		p, err := r.cfg.HostPortAllocator()
		if err != nil {
			r.drop(deploymentID)
			return nil, fmt.Errorf("port allocation: %w", err)
		}
		hostPort = p
		plan.HostPort = hostPort
	} else if r.ports != nil && !r.ports.Reserve(hostPort) {
		r.drop(deploymentID)
		return nil, fmt.Errorf("worker port %d is in use", hostPort)
	}
	d.hostPort = hostPort

	// Pull. Surface progress as deployment logs (visible in the dashboard's
	// terminal while the container does not yet exist).
	r.setState(deploymentID, StatePulling)
	// An image already here needs no registry, which is the only way a node
	// with no egress can start one. Matches image_pull_policy: IfNotPresent
	// on the Kubernetes path.
	pullCtx, cancel := context.WithTimeout(ctx, r.cfg.PullTimeout)
	inspectCtx, cancelInspect := context.WithTimeout(pullCtx, 10*time.Second)
	present, err := r.cfg.Docker.ImageExists(inspectCtx, plan.Image)
	cancelInspect()
	if err != nil {
		d.prog.append("Could not check for a local " + plan.Image + ": " + err.Error())
	}
	if present {
		d.prog.append("Image " + plan.Image + " is already on this node.")
	} else if r.cfg.LocalImagesOnly {
		cancel()
		issue := fmt.Errorf("required local image %s unavailable; registry pulls disabled", plan.Image)
		d.prog.append(issue.Error())
		d.prog.markFailed()
		r.setState(deploymentID, StateFailed)
		r.drop(deploymentID)
		return nil, issue
	} else {
		d.prog.append("Pulling image " + plan.Image + " …")
		if err := r.cfg.Docker.Pull(pullCtx, plan.Image, func(line string) {
			d.prog.append(line)
		}); err != nil {
			cancel()
			d.prog.append("Failed: pull: " + err.Error())
			d.prog.markFailed()
			r.setState(deploymentID, StateFailed)
			r.drop(deploymentID)
			return nil, fmt.Errorf("pull: %w", err)
		}
	}
	cancel()
	d.prog.append("Image ready. Creating container…")

	// Create + start.
	spec, err := dockerclient.BuildContainerSpec(plan, r.cfg.Network)
	if err != nil {
		d.prog.append("Failed: spec: " + err.Error())
		d.prog.markFailed()
		r.setState(deploymentID, StateFailed)
		r.drop(deploymentID)
		return nil, fmt.Errorf("spec: %w", err)
	}
	labelForRecovery(spec, r.cfg.WorkerID, deploymentID, plan)
	// A cancelled create can leave an orphan. Never force-remove a
	// same-name container without verifying its worker and deployment.
	if err := r.cfg.Docker.RemoveByName(ctx, spec.Name, r.cfg.WorkerID, deploymentID); err != nil {
		d.prog.append("Cannot clear stale container: " + err.Error())
		d.prog.markFailed()
		r.drop(deploymentID)
		return nil, fmt.Errorf("clear stale container: %w", err)
	}

	cid, err := r.cfg.Docker.Create(ctx, spec)
	if err != nil {
		d.prog.append("Failed: create: " + err.Error())
		d.prog.markFailed()
		r.setState(deploymentID, StateFailed)
		r.drop(deploymentID)
		return nil, fmt.Errorf("create: %w", err)
	}
	r.setContainerID(deploymentID, cid)

	r.setState(deploymentID, StateStarting)
	d.prog.append("Starting container…")
	if err := r.cfg.Docker.Start(ctx, cid); err != nil {
		d.prog.append("Failed: start: " + err.Error())
		d.prog.markFailed()
		r.abortStartup(deploymentID, cid, false)
		return nil, fmt.Errorf("start: %w", err)
	}
	// Container is up — hand off log following to real container logs.
	d.prog.append("Container started. Streaming container logs…")
	d.prog.markContainerStarted(cid)

	endpoint := r.modelEndpoint(plan)
	probeURL := endpoint + plan.ReadyPath
	if !r.waitReady(ctx, probeURL, r.readinessTimeout(plan)) {
		r.abortStartup(deploymentID, cid, true)
		if err := ctx.Err(); err != nil {
			return nil, err
		}
		return nil, errors.New("readiness probe timed out")
	}

	if err := ollamaPullIfNeeded(ctx, plan, endpoint, r.cfg.PullTimeout); err != nil {
		r.abortStartup(deploymentID, cid, true)
		return nil, fmt.Errorf("ollama pull-after-ready: %w", err)
	}

	r.mu.Lock()
	d.containerID = cid
	d.pinDigest = pinDigest(plan.PinnedModel)
	d.endpointURL = endpoint
	d.plan = plan
	r.mu.Unlock()

	r.setState(deploymentID, StateRunning)
	if r.StatusOf(deploymentID) == StateStopping {
		return nil, context.Canceled
	}
	return &LoadResult{EndpointURL: endpoint}, nil
}

// UnloadModel stops and removes the container for deploymentID. Absent is OK.
func (r *Runtime) UnloadModel(ctx context.Context, deploymentID string) error {
	r.mu.Lock()
	d := r.deployments[deploymentID]
	if d != nil {
		d.beginStop()
	}
	r.mu.Unlock()
	if d == nil {
		return nil
	}
	return r.unload(ctx, deploymentID, d)
}

// Caller holds d.init until finish. Register under r.mu so a withdrawal
// can interrupt a pull or readiness wait before unload acquires d.init.
func (r *Runtime) startupContext(parent context.Context, d *deployment) (context.Context, context.CancelFunc) {
	ctx, cancel := context.WithCancel(parent)
	r.mu.Lock()
	if d.state == StateStopping {
		cancel()
	} else {
		d.cancelStartup = cancel
	}
	r.mu.Unlock()
	return ctx, func() {
		cancel()
		r.mu.Lock()
		d.cancelStartup = nil
		r.mu.Unlock()
	}
}

// Caller holds r.mu. Once withdrawn, an old probe or load completion
// cannot publish this generation again while Docker is stopping it.
func (d *deployment) beginStop() {
	d.state = StateStopping
	if d.cancelStartup != nil {
		d.cancelStartup()
	}
}

func (r *Runtime) unload(ctx context.Context, deploymentID string, d *deployment) error {
	d.init.Lock()
	defer d.init.Unlock()
	if !r.current(deploymentID, d) {
		return nil
	}
	if err := ctx.Err(); err != nil {
		return err
	}

	if d.containerID != "" {
		timeout := d.plan.StopTimeoutSeconds
		if timeout <= 0 {
			timeout = 10
		}
		if err := r.cfg.Docker.Stop(ctx, d.containerID, timeout); err != nil {
			return fmt.Errorf("stop: %w", err)
		}
		if err := r.cfg.Docker.Remove(ctx, d.containerID); err != nil {
			return fmt.Errorf("remove: %w", err)
		}
	}
	r.drop(deploymentID)
	return nil
}

func (r *Runtime) abortStartup(id, cid string, started bool) {
	ctx, cancel := cleanupCtx()
	defer cancel()
	if started {
		_ = r.cfg.Docker.Stop(ctx, cid, 5)
	}
	if err := r.cfg.Docker.Remove(ctx, cid); err != nil && r.StatusOf(id) == StateStopping {
		// Leave the container and port with the waiting unload. It will
		// retry removal and report any persistent failure to the controller.
		return
	}
	r.setState(id, StateFailed)
	r.drop(id)
}

// cleanupCtx returns a short-lived context for best-effort teardown (Stop /
// Remove) that MUST run even when the caller's ctx was cancelled — e.g. a
// control-plane restart broke the control channel and cancelled the load
// request mid-flight. Using the (possibly cancelled) request ctx for cleanup
// would no-op the Stop/Remove and leak the container, which is the root cause
// of the "container name already in use" stuck-DEPLOYING failure.
func cleanupCtx() (context.Context, context.CancelFunc) {
	return context.WithTimeout(context.Background(), 30*time.Second)
}

// internal mutators -----------------------------------------------------------

func (r *Runtime) getOrCreate(deploymentID string) *deployment {
	r.mu.Lock()
	defer r.mu.Unlock()
	d, ok := r.deployments[deploymentID]
	if !ok {
		d = &deployment{
			state:     StateAbsent,
			prog:      newProgressLog(),
			enteredAt: make(map[State]time.Time),
		}
		r.deployments[deploymentID] = d
	} else if d.prog == nil {
		d.prog = newProgressLog()
	}
	return d
}

func (r *Runtime) setState(id string, s State) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if d, ok := r.deployments[id]; ok && d.state != StateStopping {
		d.state = s
		d.enteredAt[s] = time.Now()
	}
}

func (r *Runtime) setContainerID(id, cid string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if d, ok := r.deployments[id]; ok {
		d.containerID = cid
	}
}

func (r *Runtime) drop(id string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if d := r.deployments[id]; d != nil && r.ports != nil {
		r.ports.Release(d.hostPort)
	}
	delete(r.deployments, id)
}

// readinessTimeout returns the per-recipe readiness timeout when the plan sets
// one (e.g. diffusion, whose container loads a multi-GB model before serving
// /health), otherwise the worker's global default.
func (r *Runtime) readinessTimeout(plan recipes.Plan) time.Duration {
	if plan.ReadinessTimeout > 0 {
		return plan.ReadinessTimeout
	}
	return r.cfg.ReadinessTimeout
}

func (r *Runtime) waitReady(ctx context.Context, url string, timeout time.Duration) bool {
	deadline := time.Now().Add(timeout)
	for ctx.Err() == nil && time.Now().Before(deadline) {
		if r.cfg.ReadinessProbe(url) {
			return ctx.Err() == nil
		}
		select {
		case <-ctx.Done():
			return false
		case <-time.After(r.cfg.ReadinessPollInterval):
		}
	}
	return false
}

// httpProbe is the default readiness probe: 200 = ready.
func httpProbe(url string) bool {
	client := &http.Client{
		Timeout:       2 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
	resp, err := client.Get(url)
	if err != nil {
		return false
	}
	defer resp.Body.Close()
	return resp.StatusCode >= 200 && resp.StatusCode < 300
}
