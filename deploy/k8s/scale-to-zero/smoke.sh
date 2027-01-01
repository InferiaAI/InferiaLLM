#!/usr/bin/env bash
# Run only on a disposable Docker runner. No connection to a site cluster.
set -euo pipefail
cd "$(dirname "$0")"
umask 077
lab=$(mktemp -d)
cluster="inferia-cold-$(openssl rand -hex 8)"
export KUBECONFIG="$lab/kubeconfig" HELM_CACHE_HOME="$lab/cache" HELM_CONFIG_HOME="$lab/config" HELM_DATA_HOME="$lab/data"
unset HELM_KUBECONTEXT HELM_KUBEAPISERVER HELM_KUBETOKEN HELM_KUBECAFILE
cleanup() {
  if [[ "$?" != 0 && -f "$KUBECONFIG" ]] && [[ $(kubectl config current-context) == "kind-$cluster" ]]; then
    kubectl -n inferia-cold get deploy,pod,svc,interceptorroute,scaledobject,hpa || true
    kubectl -n keda get pod,svc || true
    kubectl -n inferia-cold get events --sort-by=.lastTimestamp | tail -20 || true
    kubectl -n keda logs -l app.kubernetes.io/component=interceptor --tail=10 || true
  fi
  kind delete cluster --name "$cluster" --kubeconfig "$KUBECONFIG"
  rm -rf -- "$lab"
}
trap cleanup EXIT

chart() {
  local name="$1" digest="$2"
  curl --fail --silent --show-error --retry 3 --max-time 90 \
    "https://kedacore.github.io/charts/$name.tgz" -o "$lab/$name.tgz"
  printf '%s  %s\n' "$digest" "$lab/$name.tgz" | sha256sum --check
}
chart keda-2.21.2 29e054e2e65804f60c2dc988c0f0f3963217f36785051d558ef7933b806cb622
chart keda-add-ons-http-0.16.0 363f7250851f948661f7301c7e3bcb33c2cf19f4e26e2247f71ae61d339abe82

kind create cluster --name "$cluster" --wait 120s --kubeconfig "$KUBECONFIG" \
  --image kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed
[[ $(kubectl config current-context) == "kind-$cluster" ]]
for namespace in inferia-cold inferia-system keda; do
  kubectl create namespace "$namespace"
done
kubectl apply -f network.yaml

# One short-lived CA and distinct identities for the two TLS hops.
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=Fixture \
  -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
  -addext 'keyUsage=critical,keyCertSign,cRLSign' \
  -addext 'subjectKeyIdentifier=hash' -keyout "$lab/ca.key" -out "$lab/ca.crt" 2>/dev/null
certificate() {
  local ns="$1" secret="$2" hostname="$3"
  openssl req -new -newkey rsa:2048 -nodes -subj "/CN=$hostname" \
    -keyout "$lab/$secret.key" -out "$lab/$secret.csr" 2>/dev/null
  cat > "$lab/ext" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=DNS:$hostname
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid:always
EOF
  openssl x509 -req -in "$lab/$secret.csr" -CA "$lab/ca.crt" -CAkey "$lab/ca.key" \
    -CAcreateserial -days 1 -extfile "$lab/ext" -out "$lab/$secret.crt"
  openssl verify -x509_strict -purpose sslserver -verify_hostname "$hostname" \
    -CAfile "$lab/ca.crt" "$lab/$secret.crt"
  kubectl -n "$ns" create secret tls "$secret" --key="$lab/$secret.key" --cert="$lab/$secret.crt"
}
certificate keda cold-proxy-tls chat-proxy.inferia-cold.svc.cluster.local
certificate inferia-cold engine-tls chat-engine.inferia-cold
kubectl -n keda create configmap cold-backend-ca --from-file="$lab/ca.crt"
helm install keda "$lab/keda-2.21.2.tgz" -n keda --wait
helm install keda-http "$lab/keda-add-ons-http-0.16.0.tgz" -n keda -f http-values.yaml \
  --set interceptor.replicas.min=1 --set interceptor.replicas.max=1 --wait

model() { kubectl -n inferia-cold "$@"; }
model create configmap fixture --from-file=smoke/server.py
model apply -f smoke/fixture.yaml
model rollout status deployment/chat-engine --timeout=120s
image=$(model get deployment chat-engine -o jsonpath='{.spec.template.spec.containers[0].image}')
kubectl -n inferia-system run gateway --image="$image" --restart=Never \
  --labels=app.kubernetes.io/name=inferia-web --overrides='{"spec":{"automountServiceAccountToken":false}}' \
  --command -- python -c 'import time; time.sleep(900)'
kubectl -n inferia-system wait --for=condition=Ready pod/gateway --timeout=120s
probe() {
  kubectl -n inferia-system exec -i gateway -- python - "$1" "$(cat "$lab/ca.crt")" < smoke/client.py
}
model apply -f route.yaml
model wait --for=condition=Ready interceptorroute/chat --timeout=90s
# Controller readiness may precede DNS and interceptor informer propagation.
for attempt in {1..10}; do
  if probe warm; then break; fi
  if [[ "$attempt" == 10 ]]; then exit 1; fi
  sleep 3
done

# Shorten the idle period only in the disposable cluster.
sed 's/cooldownPeriod: 300/cooldownPeriod: 15/' activate.yaml | model apply -f -
model wait --for=condition=Ready scaledobject/chat --timeout=90s
idle() {
  model wait --for=jsonpath='{.spec.replicas}'=0 deployment/chat-engine --timeout=180s
  model wait --for=delete pod -l app.kubernetes.io/name=chat-engine --timeout=60s
}
idle
probe cold
idle
model delete -f activate.yaml --timeout=90s
model rollout status deployment/chat-engine --timeout=90s
model wait --for=jsonpath='{.status.readyReplicas}'=1 deployment/chat-engine --timeout=90s
model delete -f route.yaml --timeout=90s
echo 'Verified TLS routing, authorization, scale to zero, cold wake, idle return and restoration.'
