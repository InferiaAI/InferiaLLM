#!/usr/bin/env bash
# Own just this container. A busy port must fail before running a test.
set -euo pipefail
sim=$(docker run --rm --detach -p 127.0.0.1:58180:58180 \
  ghcr.io/llm-d/llm-d-inference-sim:v1.1.0@sha256:d7d53cae99338eee030d79dd511ad1874916e0700d14b9860c39c7dfe7c7f617 \
  --model lab-model --port 58180 --mode echo --max-num-seqs 128 \
  --time-to-first-token 20ms --inter-token-latency 5ms)
trap 'docker stop "$sim" >/dev/null' EXIT
curl --fail --silent --retry 15 --retry-all-errors --retry-delay 2 \
  --max-time 4 http://127.0.0.1:58180/v1/models >/dev/null || {
  echo "The simulator did not start on 127.0.0.1:58180" >&2
  exit 1
}
"$@"
