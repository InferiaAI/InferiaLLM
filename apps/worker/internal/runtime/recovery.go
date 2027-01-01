package runtime

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"log"
	"strings"
	"time"

	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/runtime/dockerclient"
	"github.com/InferiaAI/InferiaLLM/apps/worker/internal/runtime/recipes"
)

// The container itself is the durable engine configuration. Labels contain
// only what the worker needs to identify and probe it. Never duplicate a
// model URL, environment, token or command in Docker's searchable labels.
func labelForRecovery(spec *dockerclient.ContainerSpec, workerID, id string, plan recipes.Plan) {
	spec.Labels["inferia.worker"] = workerID
	spec.Labels["inferia.deployment_id"] = id
	spec.Labels["inferia.recipe"] = plan.Recipe
	spec.Labels["inferia.ready_path"] = plan.ReadyPath
	spec.Labels["inferia.ready_timeout"] = plan.ReadinessTimeout.String()
	spec.Labels["inferia.pin_digest"] = pinDigest(plan.PinnedModel)
}

func pinDigest(pin string) string { return fmt.Sprintf("%x", sha256.Sum256([]byte(pin))) }

func (r *Runtime) modelEndpoint(plan recipes.Plan) string {
	if r.cfg.Docker.UsesModelNetwork() {
		return fmt.Sprintf("http://%s:%d", plan.ContainerName, plan.ContainerPort)
	}
	return fmt.Sprintf("http://%s:%d", r.cfg.AdvertiseHost, plan.HostPort)
}

// Discover runs once before accepting commands. A container found on disk
// is not permission to start it or route requests. This also reserves ports
// for exited containers before Docker has rebound them after a host reboot.
func (r *Runtime) Discover(ctx context.Context) error {
	if r.cfg.WorkerID == "" {
		return errors.New("missing worker identity")
	}
	items, err := r.cfg.Docker.ListManaged(ctx, r.cfg.WorkerID)
	if err != nil {
		return err
	}
	for _, info := range items {
		labels := info.Labels
		id := labels["inferia.deployment_id"]
		timeout, err := time.ParseDuration(labels["inferia.ready_timeout"])
		if !info.OwnedBy(r.cfg.WorkerID, id) || info.ID == "" || info.Image == "" ||
			info.Name == "" || info.HostPort < 1 || info.HostPort > 65535 || info.ContainerPort < 1 ||
			!strings.HasPrefix(labels["inferia.ready_path"], "/") || err != nil || timeout < 0 ||
			labels["inferia.pin_digest"] == "" {
			log.Printf("ignoring incomplete model container %q", info.ID)
			continue
		}
		if r.deployments[id] != nil || (r.ports != nil && !r.ports.Reserve(info.HostPort)) {
			return fmt.Errorf("conflicting model containers for deployment %s or port %d", id, info.HostPort)
		}
		d := r.getOrCreate(id)
		d.containerID = info.ID
		d.hostPort = info.HostPort
		d.pinDigest = labels["inferia.pin_digest"]
		d.state = StatePending
		d.plan = recipes.Plan{
			Recipe: labels["inferia.recipe"], Image: info.Image, ContainerName: info.Name,
			HostPort: info.HostPort, ContainerPort: info.ContainerPort,
			ReadyPath: labels["inferia.ready_path"], ReadinessTimeout: timeout,
			StopTimeoutSeconds: info.StopTimeoutSeconds,
		}
	}
	return nil
}

// Reconcile takes a snapshot before any commands on this connection. Long
// model starts run outside the WebSocket read loop. An absent snapshot from
// a legacy control plane must never be confused with an empty assignment.
func (r *Runtime) Reconcile(ctx context.Context, desired map[string]string) {
	if desired == nil || ctx.Err() != nil {
		return
	}
	for id, state := range desired {
		if id == "" || (state != "RUNNING" && state != "DEPLOYING") {
			log.Print("ignoring malformed deployment snapshot")
			return
		}
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	for id, d := range r.deployments {
		switch desired[id] {
		case "DEPLOYING":
			// The linker replays LoadModel, including engine-specific setup.
		case "RUNNING":
			go func() {
				d.init.Lock()
				defer d.init.Unlock()
				if !r.current(id, d) || ctx.Err() != nil || r.StatusOf(id) == StateStopping {
					return
				}
				if err := r.resume(ctx, id, d, nil); err != nil && ctx.Err() == nil {
					log.Printf("could not recover deployment %s: %v", id, err)
				}
			}()
		default:
			// The assignment ended while we were disconnected. Immediately
			// withdraw its route, then clean up only this exact generation.
			d.beginStop()
			go func() {
				if err := r.unload(ctx, id, d); err != nil && ctx.Err() == nil {
					log.Printf("could not unload unassigned deployment %s: %v", id, err)
				}
			}()
		}
	}
	for id, state := range desired {
		if state == "RUNNING" && r.deployments[id] == nil {
			log.Printf("deployment %s has no local container; redeployment required", id)
		}
	}
}

func (r *Runtime) current(id string, d *deployment) bool {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.deployments[id] == d
}

// Caller holds d.init. A controller-only reconnect keeps a healthy route
// available. After a process or host restart we publish it only after the
// model responds on the actual proxy address and the same ID is still live.
func (r *Runtime) resume(parent context.Context, id string, d *deployment, replay *recipes.Plan) (err error) {
	ctx, cancel := context.WithCancel(parent)
	r.mu.Lock()
	if d.state == StateStopping || ctx.Err() != nil {
		r.mu.Unlock()
		cancel()
		return context.Canceled
	}
	d.cancelRecovery = cancel
	r.mu.Unlock()
	defer func() {
		cancel()
		r.mu.Lock()
		d.cancelRecovery = nil
		if err != nil && d.state != StateStopping {
			d.state = StateFailed
		}
		r.mu.Unlock()
	}()
	info, err := r.cfg.Docker.Inspect(ctx, d.containerID)
	if err != nil {
		return err
	}
	if !info.OwnedBy(r.cfg.WorkerID, id) || info.ID != d.containerID ||
		info.Name != d.plan.ContainerName || info.HostPort != d.hostPort ||
		info.ContainerPort != d.plan.ContainerPort {
		return errors.New("model container identity or binding changed")
	}
	endpoint := r.modelEndpoint(d.plan)
	if info.Running && r.StatusOf(id) == StateRunning && r.cfg.ReadinessProbe(endpoint+d.plan.ReadyPath) {
		return nil
	}
	if ctx.Err() != nil {
		return ctx.Err()
	}
	r.setState(id, StateStarting)
	if !info.Running {
		if info.Status != "exited" && info.Status != "created" {
			return fmt.Errorf("cannot resume container in state %s", info.Status)
		}
		if err := r.cfg.Docker.Start(ctx, d.containerID); err != nil {
			return err
		}
	}
	d.prog.markContainerStarted(d.containerID)
	if !r.waitReady(ctx, endpoint+d.plan.ReadyPath, r.readinessTimeout(d.plan)) {
		return errors.New("model did not become ready")
	}
	if replay != nil {
		if err := ollamaPullIfNeeded(ctx, *replay, endpoint, r.cfg.PullTimeout); err != nil {
			return err
		}
	}
	info, err = r.cfg.Docker.Inspect(ctx, d.containerID)
	if err != nil {
		return err
	}
	if !info.Running || info.ID != d.containerID || info.Name != d.plan.ContainerName {
		return errors.New("model container changed while waiting for readiness")
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	if ctx.Err() != nil || d.state == StateStopping {
		return context.Canceled
	}
	d.endpointURL = endpoint
	d.state = StateRunning
	d.enteredAt[StateRunning] = time.Now()
	return nil
}
