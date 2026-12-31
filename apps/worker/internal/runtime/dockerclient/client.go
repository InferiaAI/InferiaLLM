package dockerclient

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/netip"
	"os"

	"github.com/containerd/errdefs"
	"github.com/moby/moby/api/types/container"
	"github.com/moby/moby/api/types/network"
	"github.com/moby/moby/client"
)

// Client is the narrow surface the runtime needs from docker. Implemented by
// dockerEngine (real SDK) and by the fake in fake/fake.go for tests.
type Client interface {
	Ping(ctx context.Context) error
	EnsureNetwork(ctx context.Context, name string) error
	// Pull fetches the image. onProgress, when non-nil, receives throttled
	// human-readable progress lines (e.g. "Pulling image… 42% (14.7 GB / 35.0 GB)")
	// so callers can surface pull progress as logs. Pass nil to ignore progress.
	Pull(ctx context.Context, image string, onProgress func(line string)) error
	// ImageExists checks the exact recipe reference in the local Docker store.
	ImageExists(ctx context.Context, image string) (bool, error)
	Create(ctx context.Context, spec *ContainerSpec) (containerID string, err error)
	Start(ctx context.Context, containerID string) error
	Stop(ctx context.Context, containerID string, timeoutSeconds int) error
	Remove(ctx context.Context, containerID string) error
	// RemoveByName force-removes a container identified by NAME (not ID). A
	// missing container is a no-op (returns nil). Used to clear a stale
	// container occupying a deployment's fixed name before (re)creating it, so
	// a load is idempotent across orphaned prior attempts.
	RemoveByName(ctx context.Context, name string) error
	Inspect(ctx context.Context, containerID string) (*Inspect, error)
	Logs(ctx context.Context, containerID string, lines int) ([]byte, error)
}

// Inspect is the subset of container state we read.
type Inspect struct {
	ID       string
	Running  bool
	ExitCode int
	Status   string // running | exited | created | dead
}

// NewEngine returns a Client backed by the real Docker SDK.
func NewEngine(dockerHost string) (Client, error) {
	c, err := client.New(client.WithHost(dockerHost))
	if err != nil {
		return nil, err
	}
	return &dockerEngine{cli: c}, nil
}

// Raw returns the underlying Docker SDK client. Exposed for auxiliary
// endpoints (admin/logs, admin/shell) that need APIs beyond the narrow
// Client interface — specifically streaming ContainerLogs and exec
// hijack, which would clutter the test fake otherwise.
func (e *dockerEngine) Raw() *client.Client { return e.cli }

// RawAccessor is implemented by clients that wrap the real Docker SDK.
type RawAccessor interface {
	Raw() *client.Client
}

type dockerEngine struct {
	cli *client.Client
}

func (e *dockerEngine) Ping(ctx context.Context) error {
	_, err := e.cli.Ping(ctx, client.PingOptions{})
	return err
}

func (e *dockerEngine) EnsureNetwork(ctx context.Context, name string) error {
	nets, err := e.cli.NetworkList(ctx, client.NetworkListOptions{})
	if err != nil {
		return err
	}
	found := false
	for _, n := range nets.Items {
		if n.Name == name {
			found = true
			break
		}
	}
	if !found {
		if _, err = e.cli.NetworkCreate(ctx, name, client.NetworkCreateOptions{
			Driver: "bridge",
			Labels: map[string]string{"inferia.managed_by": "inferia-worker"},
		}); err != nil {
			return err
		}
	}
	// Self-attach to the network so the worker can resolve sibling model
	// containers by name during readiness probes. The hostname of a Docker
	// container is the first 12 chars of its ID by default; ContainerInspect
	// accepts that as the ID.
	host, herr := os.Hostname()
	if herr != nil || host == "" {
		return nil // best-effort
	}
	info, ierr := e.cli.ContainerInspect(ctx, host, client.ContainerInspectOptions{})
	if ierr != nil || info.Container.NetworkSettings == nil {
		return nil // not running as a container, or short-id mismatch
	}
	if _, attached := info.Container.NetworkSettings.Networks[name]; attached {
		return nil
	}
	if _, cerr := e.cli.NetworkConnect(ctx, name, client.NetworkConnectOptions{Container: info.Container.ID}); cerr != nil {
		// Don't fail boot — operator can always attach manually if this
		// fails on their host.
		return nil
	}
	return nil
}

func (e *dockerEngine) ImageExists(ctx context.Context, img string) (bool, error) {
	_, err := e.cli.ImageInspect(ctx, img)
	if errdefs.IsNotFound(err) {
		return false, nil
	}
	return err == nil, err
}

func (e *dockerEngine) Pull(ctx context.Context, img string, onProgress func(line string)) error {
	rc, err := e.cli.ImagePull(ctx, img, client.ImagePullOptions{})
	if err != nil {
		return err
	}
	// Wait consumes the stream and reports errors embedded in a 200 response.
	if onProgress == nil {
		return rc.Wait(ctx)
	}
	defer rc.Close()
	// Otherwise decode the per-line progress JSON, fold it into an overall
	// percentage, and emit throttled summary lines.
	tracker := newPullProgressTracker()
	dec := json.NewDecoder(rc)
	for {
		var m pullMessage
		if derr := dec.Decode(&m); derr != nil {
			if derr == io.EOF {
				return nil
			}
			return fmt.Errorf("invalid pull progress: %w", derr)
		}
		if m.Error != "" {
			return fmt.Errorf("pull: %s", m.Error)
		}
		if line, ok := tracker.update(m); ok {
			onProgress(line)
		}
	}
}

func (e *dockerEngine) Create(ctx context.Context, spec *ContainerSpec) (string, error) {
	containerPort, err := network.ParsePort(trimAfter(spec.PortBinding.ContainerPort, '/') + "/tcp")
	if err != nil {
		return "", fmt.Errorf("port parse: %w", err)
	}

	hostIP, err := netip.ParseAddr(spec.PortBinding.HostIP)
	if err != nil {
		return "", fmt.Errorf("host IP parse: %w", err)
	}
	exposed := network.PortSet{containerPort: struct{}{}}
	portMap := network.PortMap{
		containerPort: []network.PortBinding{
			{HostIP: hostIP, HostPort: spec.PortBinding.HostPort},
		},
	}

	envSlice := make([]string, 0, len(spec.Env))
	for k, v := range spec.Env {
		envSlice = append(envSlice, k+"="+v)
	}

	cfg := &container.Config{
		Image:        spec.Image,
		Cmd:          spec.Cmd,
		Env:          envSlice,
		ExposedPorts: exposed,
		Labels:       spec.Labels,
	}
	// Keep a direct docker stop consistent with an unload from the controller.
	if spec.StopTimeoutSeconds > 0 {
		cfg.StopTimeout = &spec.StopTimeoutSeconds
	}

	hostCfg := &container.HostConfig{
		PortBindings:  portMap,
		RestartPolicy: container.RestartPolicy{Name: container.RestartPolicyMode(spec.RestartPolicy)},
	}
	if len(spec.GPUDeviceIDs) > 0 {
		hostCfg.Resources.DeviceRequests = []container.DeviceRequest{
			{
				Driver:       "nvidia",
				DeviceIDs:    spec.GPUDeviceIDs,
				Capabilities: spec.GPUCapabilities,
			},
		}
	}

	netCfg := &network.NetworkingConfig{
		EndpointsConfig: map[string]*network.EndpointSettings{
			spec.NetworkName: {NetworkID: spec.NetworkName},
		},
	}

	resp, err := e.cli.ContainerCreate(ctx, client.ContainerCreateOptions{
		Config: cfg, HostConfig: hostCfg, NetworkingConfig: netCfg, Name: spec.Name,
	})
	if err != nil {
		return "", err
	}
	return resp.ID, nil
}

func (e *dockerEngine) Start(ctx context.Context, id string) error {
	_, err := e.cli.ContainerStart(ctx, id, client.ContainerStartOptions{})
	return err
}

func (e *dockerEngine) Stop(ctx context.Context, id string, timeoutSeconds int) error {
	_, err := e.cli.ContainerStop(ctx, id, client.ContainerStopOptions{Timeout: &timeoutSeconds})
	return err
}

func (e *dockerEngine) Remove(ctx context.Context, id string) error {
	_, err := e.cli.ContainerRemove(ctx, id, client.ContainerRemoveOptions{Force: true})
	return err
}

func (e *dockerEngine) RemoveByName(ctx context.Context, name string) error {
	// ContainerRemove accepts a name or an ID. Force-remove so a created (not
	// yet started) or running stale container is cleared in one call. A
	// not-found error means there is nothing to clear — treat it as success.
	_, err := e.cli.ContainerRemove(ctx, name, client.ContainerRemoveOptions{Force: true})
	if err != nil && !errdefs.IsNotFound(err) {
		return err
	}
	return nil
}

func (e *dockerEngine) Inspect(ctx context.Context, id string) (*Inspect, error) {
	info, err := e.cli.ContainerInspect(ctx, id, client.ContainerInspectOptions{})
	if err != nil {
		return nil, err
	}
	state := info.Container.State
	if state == nil {
		return nil, fmt.Errorf("missing state in container inspection")
	}
	return &Inspect{
		ID:       info.Container.ID,
		Running:  state.Running,
		ExitCode: state.ExitCode,
		Status:   string(state.Status),
	}, nil
}

func (e *dockerEngine) Logs(ctx context.Context, id string, lines int) ([]byte, error) {
	rc, err := e.cli.ContainerLogs(ctx, id, client.ContainerLogsOptions{
		ShowStdout: true,
		ShowStderr: true,
		Tail:       fmt.Sprintf("%d", lines),
	})
	if err != nil {
		return nil, err
	}
	defer rc.Close()
	return io.ReadAll(rc)
}

func trimAfter(s string, sep byte) string {
	for i := 0; i < len(s); i++ {
		if s[i] == sep {
			return s[:i]
		}
	}
	return s
}

// Ensure encoding/json stays imported (used for debug helpers; keep dep stable
// across edits).
var _ = json.Marshal
