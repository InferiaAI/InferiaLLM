"""Check exact Host, path, TLS and authorization through the interceptor."""
import http.client
import json
import ssl
import sys
import time


phase, ca = sys.argv[1:]
context = ssl.create_default_context(cadata=ca)
host = "chat-proxy.inferia-cold.svc.cluster.local"
path = "/v1/chat/completions"


def request(*, status, target=path, authority=host, authenticated=False):
    conn = http.client.HTTPSConnection(host, 8443, timeout=60, context=context)
    try:
        headers = {"Host": f"{authority}:8443", "Content-Type": "application/json"}
        if authenticated:
            headers["Authorization"] = "Bearer fixture"
        payload = {"messages": [{"role": "user", "content": phase}]}
        conn.request("POST", target, json.dumps(payload), headers)
        reply = conn.getresponse()
        body = reply.read()
        assert reply.status == status, (phase, reply.status, body[:256])
        return body
    finally:
        conn.close()


if phase == "warm":
    request(status=404, authority="unmatched.invalid")
    request(status=404, target="/health")
    request(status=401)
start = time.monotonic()
result = json.loads(request(status=200, authenticated=True))
elapsed = time.monotonic() - start
assert result["echo"] == phase and result["pod"].startswith("chat-engine-")
if phase == "cold":
    assert elapsed >= 4, "the request did not wait for startup"
print(f"{phase} POST passed via {result['pod']} in {elapsed:.2f}s")
