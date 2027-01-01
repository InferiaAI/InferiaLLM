# Serve on AMD Instinct with Kubernetes

Use this option for an operator-managed Kubernetes cluster with AMD GPUs. A site profile selects the devices and the ROCm build of vLLM. Customers keep the same model name and API. Standalone workers and the default Kubernetes setup still use NVIDIA.

The example uses **four Linux x86-64 hosts with eight matching, unpartitioned Instinct GPUs each**. One chat model starts with four copies and can grow to 24. Eight GPUs remain for recovery if the cluster reserves them. Measure throughput on your hardware before promising capacity.

## Check the devices

1. Have the cluster owner verify the GPU model, driver and ROCm compatibility and install the [AMD GPU Operator device plugin](https://instinct.docs.amd.com/projects/gpu-operator/en/main/device_plugin/device-plugin.html). Use the plugin's extended resources. This path does not create Dynamic Resource Allocation claims.
2. Run `amd-smi list` on each host and confirm eight devices. Label only the verified nodes `inferia.ai/fleet=instinct`. From an operator shell, check the context and the inventory.

```sh
kubectl config current-context
kubectl get nodes -l inferia.ai/fleet=instinct
kubectl get nodes -l inferia.ai/fleet=instinct -o json | jq -r '
  .items[] | [.metadata.name, .status.allocatable["amd.com/gpu"], .spec.unschedulable // false] | @tsv'
```

Stop if any host is unavailable, cordoned or missing devices. Subtract units already requested by other workloads. The plugin can count GPU partitions as individual devices under `amd.com/gpu`. For a different advertised resource, update **both** `gpu_resource` and the quota's `requests.<resource>`. Recheck memory and parallelism per allocated unit.

## Set up a new site

Start with the [fleet prerequisites and control plane](fleet.md#2-prepare-the-installation). Set `SITE` to a **new private copy** of `deploy/k8s`. Before rendering or applying anything, select the [Instinct profile](../../deploy/k8s/amd/profile.yaml) and [matching quota](../../deploy/k8s/amd/quota.yaml) in that copy.

```sh
: "${SITE:?path to the private k8s copy}"
cp "$SITE/amd/profile.yaml" "$SITE/fleet/profile.yaml"
cp "$SITE/amd/quota.yaml" "$SITE/fleet/quota.yaml"
python -m providers.k8s.profile "$SITE/fleet/profile.yaml"
python -c 'from orchestration.recipes import resolve; print(resolve("vllm", "rocm").image)'
```

The [engine recipe](../../src/orchestration/recipes/engines.yaml) pins [vLLM ROCm 0.22.1](https://docs.vllm.ai/en/v0.22.1/deployment/docker/) by digest. It requests two CPU cores and 32 GiB of host memory per copy. Each copy gets a 50 GiB claim. Verify headroom for model loading and the largest supported batch. Pre-stage the printed image, scan it and confirm its compatibility with your hosts. A private mirror must use a digest-pinned `image` in the profile with the same `vllm serve` entrypoint. Verify shutdown behavior separately on custom images.

The plugin assigns devices. If permissions require the host's video and render groups, check `getent group video render` and the device owners on every eligible host. Set `device_group_ids` to the required numeric IDs in the site profile only when consistent across hosts. Pods drop all capabilities. Keep host IPC and privileged access disabled. Deployment requests cannot override device visibility, library paths or the operator's image.

## Verify a private launch

Continue with [Connect the controller](fleet.md#3-connect-the-controller) and the fleet's pinned chat recipe. Use a dedicated serving namespace. The adapter lists vLLM recipes for this profile. The quota reserves no devices and caps the entire namespace at 24 AMD units and zero NVIDIA units. Keep separate controllers and namespaces for different hardware profiles.

Check the running image and device request for each pod.

```sh
kubectl -n inferia-models get pods -l inferia-engine=vllm -o json | jq -r '
  .items[] | [.metadata.name, .spec.nodeName, .spec.containers[0].resources.requests["amd.com/gpu"],
             .status.containerStatuses[0].imageID, .status.containerStatuses[0].ready] | @tsv'
```

Confirm the four ready copies see only their assigned devices and reject unauthenticated inference. Run a private [streaming request](../../README.md#send-a-request), then [measure](tuning.md) quality, tail latency, throughput and memory as load rises. Test scale-out, host loss and stream draining. The configuration tests cover scheduling and generated Kubernetes objects. The [site acceptance checks](acceptance.md) require the actual GPU fleet. For rollback, drain the new deployment and restore the previous reviewed profile, quota and catalog together.
