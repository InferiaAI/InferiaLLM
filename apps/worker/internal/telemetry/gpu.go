package telemetry

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// GPUInfo describes one GPU's current memory state.
type GPUInfo struct {
	Name           string
	MemoryTotalMiB uint64
	MemoryUsedMiB  uint64
	UtilPct        float64 // 0..100; 0 when nvidia-smi unavailable or unparseable
}

// commandRunner returns combined stdout of nvidia-smi.
type commandRunner func() (string, error)

// devLister returns the names of files in /dev whose path matches the
// nvidia[0-9]+ pattern. Pulled out as an indirection so unit tests can
// substitute a fake listing without writing to the host /dev.
type devLister func() ([]string, error)

func defaultNvidiaSMI() (string, error) {
	// A stuck driver must not block registration or future heartbeats.
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx,
		"nvidia-smi",
		"--query-gpu=name,memory.total,memory.used,utilization.gpu",
		"--format=csv,noheader,nounits",
	)
	cmd.WaitDelay = time.Second
	out, err := cmd.Output()
	if ctx.Err() != nil {
		return "", ctx.Err()
	}
	if err != nil {
		return "", err
	}
	return string(out), nil
}

func defaultListDev() ([]string, error) {
	entries, err := os.ReadDir("/dev")
	if err != nil {
		return nil, err
	}
	out := make([]string, 0, len(entries))
	for _, e := range entries {
		out = append(out, e.Name())
	}
	return out, nil
}

// CheckGPUs verifies inventory before consuming a registration token.
// Every reported card needs a usable model and memory capacity.
func CheckGPUs() ([]GPUInfo, error) {
	return checkGPUs(defaultNvidiaSMI)
}

func checkGPUs(run commandRunner) ([]GPUInfo, error) {
	out, err := run()
	if err != nil {
		return nil, fmt.Errorf("nvidia-smi: %w", err)
	}
	gpus, err := parseNvidiaSMI(out)
	if err != nil || len(gpus) == 0 || len(gpus) != len(strings.Split(strings.TrimSpace(out), "\n")) {
		return nil, errors.New("no GPUs or incomplete output from nvidia-smi")
	}
	for i, gpu := range gpus {
		if gpu.Name == "" || gpu.Name == "[N/A]" || gpu.MemoryTotalMiB == 0 || gpu.MemoryUsedMiB > gpu.MemoryTotalMiB {
			return nil, fmt.Errorf("invalid GPU name or memory on row %d", i+1)
		}
	}
	return gpus, nil
}

// ReadGPU keeps CPU hosts usable and falls back to a count of device files
// when the driver is unavailable. This fallback has no memory information.
func ReadGPU() ([]GPUInfo, error) {
	return readGPUFrom(defaultNvidiaSMI, defaultListDev)
}

func readGPUFrom(run commandRunner, listDev devLister) ([]GPUInfo, error) {
	out, err := run()
	if err == nil {
		gpus, perr := parseNvidiaSMI(out)
		// nvidia-smi succeeded and returned at least one GPU — trust it.
		if perr == nil && len(gpus) > 0 {
			return gpus, nil
		}
	}
	// nvidia-smi missing, errored, or yielded no GPUs. Try /dev fallback —
	// in distroless containers with `--gpus all` the runtime mounts
	// /dev/nvidia0, /dev/nvidia1, ... even though no nvidia binaries
	// were copied into the image.
	gpus := readGPUFromDevices(listDev)
	if len(gpus) > 0 {
		return gpus, nil
	}
	// No GPUs visible by either path. Return empty (no error) so the
	// host stays usable for CPU-only deployments — placement just
	// skips it for GPU workloads.
	return nil, nil
}

var nvidiaDevRe = regexp.MustCompile(`^nvidia[0-9]+$`)

// readGPUFromDevices counts /dev/nvidia[0-9]+ files. /dev/nvidiactl,
// /dev/nvidia-uvm, /dev/nvidia-modeset, etc. are NOT counted — those
// exist once per host regardless of GPU count and would inflate the
// total. Returns empty slice (never nil-with-error) for any error so
// the fallback is non-fatal.
func readGPUFromDevices(listDev devLister) []GPUInfo {
	entries, err := listDev()
	if err != nil {
		return nil
	}
	var gpus []GPUInfo
	for _, name := range entries {
		if nvidiaDevRe.MatchString(name) {
			gpus = append(gpus, GPUInfo{Name: "NVIDIA"})
		}
	}
	return gpus
}

// parseNvidiaSMI parses CSV output from nvidia-smi queried with
// --query-gpu=name,memory.total,memory.used,utilization.gpu.
// Some driver versions emit names with embedded commas, so we always
// interpret the last THREE CSV fields as memory.total, memory.used, and
// utilization.gpu, and rejoin everything before as the name.
// If utilization.gpu is unparseable (e.g. "[N/A]"), UtilPct defaults to 0
// and the GPU is still included.
func parseNvidiaSMI(s string) ([]GPUInfo, error) {
	var gpus []GPUInfo
	for _, line := range strings.Split(s, "\n") {
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		parts := strings.Split(line, ",")
		if len(parts) < 4 {
			continue
		}
		utilRaw := strings.TrimSpace(parts[len(parts)-1])
		usedRaw := strings.TrimSpace(parts[len(parts)-2])
		totalRaw := strings.TrimSpace(parts[len(parts)-3])
		nameParts := parts[:len(parts)-3]
		for i, p := range nameParts {
			nameParts[i] = strings.TrimSpace(p)
		}
		name := strings.Join(nameParts, ", ")

		total, err := strconv.ParseUint(totalRaw, 10, 64)
		if err != nil {
			continue
		}
		used, err := strconv.ParseUint(usedRaw, 10, 64)
		if err != nil {
			continue
		}
		util, uerr := strconv.ParseFloat(utilRaw, 64)
		if uerr != nil {
			util = 0
		}
		gpus = append(gpus, GPUInfo{
			Name:           name,
			MemoryTotalMiB: total,
			MemoryUsedMiB:  used,
			UtilPct:        util,
		})
	}
	return gpus, nil
}
