#!/usr/bin/env bash
# No access to the operator's kubeconfig. Run from the repository root.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../../.."
for tool in kind helm kubectl docker python curl openssl initdb postgres redis-server; do
  command -v "$tool" >/dev/null || { echo "Missing $tool" >&2; exit 1; }
done
python -c 'import kubernetes, inferia_managed_endpoints'
lab=$(mktemp -d "${TMPDIR:-/tmp}/inferia-k8s.XXXXXXXX")
cluster="inf-$(openssl rand -hex 8)"
export KUBECONFIG="$lab/kubeconfig" HELM_CACHE_HOME="$lab/cache" HELM_CONFIG_HOME="$lab/config" HELM_DATA_HOME="$lab/data"
unset HELM_KUBECONTEXT HELM_KUBEAPISERVER HELM_KUBETOKEN HELM_KUBECAFILE INFERIA_API_KEY KUBERNETES_SERVICE_HOST K8S_CONTEXT K8S_CONFIG_PATH
cleanup() {
  if [[ "$?" != 0 && -f "$KUBECONFIG" ]] && [[ $(kubectl config current-context) == "kind-$cluster" ]]; then
    kubectl -n inferia-models get pods,sts,svc,hpa,scaledobject || true
    kubectl -n inferia-models get events --sort-by=.lastTimestamp | tail -15 || true
    kubectl -n keda get pods || true
  fi
  kind delete cluster --name "$cluster" --kubeconfig "$KUBECONFIG"
  rm -rf -- "$lab"
}
trap cleanup EXIT
fetch() {
  if [[ -n ${INFERIA_LAB_ARTIFACTS:-} && -f "$INFERIA_LAB_ARTIFACTS/$2" ]]; then
    cp "$INFERIA_LAB_ARTIFACTS/$2" "$lab/$2"
  else
    curl --fail --silent --show-error --location --retry 3 --max-time 300 "$1" -o "$lab/$2"
  fi
  python - "$lab/$2" "$3" <<'PY'
import hashlib, sys
with open(sys.argv[1], 'rb') as src:
    if hashlib.file_digest(src, "sha256").hexdigest() != sys.argv[2]:
        raise SystemExit("Unexpected download checksum")
PY
}
fetch https://kedacore.github.io/charts/keda-2.21.2.tgz keda.tgz \
  29e054e2e65804f60c2dc988c0f0f3963217f36785051d558ef7933b806cb622
fetch https://codeload.github.com/llm-d/llm-d-router/tar.gz/refs/tags/v1.0.0 router.tgz \
  f8cefae94169cd182ffbbbf3fd118b7eac89d8286b310744f27c810c15ebb6a6
fetch https://raw.githubusercontent.com/kubernetes-sigs/gateway-api-inference-extension/refs/tags/v1.6.2/config/crd/bases/inference.networking.k8s.io_inferencepools.yaml pool.yaml \
  ff84d3d3b1fbd48ddeb0a2646bba9f008f1692871417dfca30a29a625258e19b
tar -xzf "$lab/router.tgz" -C "$lab" llm-d-router-1.0.0/config
config="$lab/llm-d-router-1.0.0/config"
chart="$config/charts/llm-d-router-standalone"
helm dependency build "$chart"
kind create cluster --name "$cluster" --kubeconfig "$KUBECONFIG" --wait 180s \
  --image kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed \
  --config - <<'YAML'
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
nodes:
- role: control-plane
- role: worker
- role: worker
- role: worker
- role: worker
YAML
[[ $(kubectl config current-context) == "kind-$cluster" ]]
kubectl wait node --all --for=condition=Ready --timeout=180s
for node in $(kubectl get nodes -l '!node-role.kubernetes.io/control-plane' -o name); do
  kubectl label "$node" inferia.ai/lab=gpu
  kubectl patch "$node" --subresource=status --type=json \
    -p='[{"op":"add","path":"/status/capacity/nvidia.com~1gpu","value":"1"}]'
done
kubectl create namespace inferia-models
model() { kubectl -n inferia-models "$@"; }
model apply -f deploy/k8s/gpu-quota.yaml -f deploy/k8s/orchestration-role.yaml \
  -f deploy/k8s/lab/metrics.yaml -f deploy/k8s/lab/render.yaml
kubectl apply -f "$config/crd/bases" -f "$lab/pool.yaml"
kubectl wait --for=condition=Established -f "$config/crd/bases" -f "$lab/pool.yaml" --timeout=120s
helm install fleet "$chart" -n inferia-models -f deploy/k8s/lab/router.yaml
helm install keda "$lab/keda.tgz" --create-namespace -n keda --wait --timeout 20m
model wait --for=condition=Available deployment --all --timeout=20m
model rollout status daemonset/render --timeout=20m
[[ $(model get daemonset/render -o jsonpath='{.status.numberReady}') == 4 ]]
python -m scripts.smoke.fleet "$cluster" "$lab/name"
name=$(cat "$lab/name")
model wait --for=condition=Ready "scaledobject/$name" --timeout=120s
python -m scripts.smoke.fleet_run "$name" "$@"
python -m scripts.smoke.fleet "$cluster" "$lab/name" --delete
model wait --for=delete pod,pvc,sts,pdb,scaledobject,service,secret -l "inferia-instance=$name" --timeout=180s
