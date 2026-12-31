"""Check multi-model wiring on the disposable lab. No model weights are required."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import threading
import wave

from scripts.smoke.simulator import api


def deploy(client, name, model, endpoint, kind="inference"):
    result = api(
        client,
        "POST",
        "/v1/deployment/deploy",
        json={
            "model_name": name,
            "inference_model": model,
            "model_version": "1",
            "engine": "vllm" if kind == "inference" else "speaches",
            "workload_type": "external",
            "model_type": kind,
            "endpoint": endpoint,
            "replicas": 1,
            "gpu_per_replica": 0,
        },
    )
    return result["deployment_id"]


def compare(client, origin):
    # Two aliases for the same engine exercise distinct routing IDs and the
    # comparison screen. This intentionally measures no difference in quality.
    second = deploy(client, "lab-echo", "lab-model", "http://127.0.0.1:58180")
    choices = api(
        client, "GET", "/management/deployment-options", params={"kind": "inference"}
    )
    models = {row["name"]: row["id"] for row in choices["items"]}
    if models.get("lab-echo") != second or "lab-model" not in models:
        raise SystemExit("The model selector did not find both lab deployments")
    saved = api(
        client,
        "POST",
        "/management/model-sets",
        json={
            "name": "Compare echo routes",
            "mode": "compare",
            "primary_id": models["lab-model"],
            "secondary_id": second,
            "max_tokens": 64,
        },
    )
    listed = api(client, "GET", "/management/model-sets")
    if listed != {"items": [saved], "total": 1}:
        raise SystemExit("Could not reopen the saved comparison")
    for name in models:
        if chat(client, origin, name, "Test route") != "Test route":
            raise SystemExit("A comparison route returned the wrong text")
    print("Verified saved comparison and both simulator routes.")
    return models["lab-model"]


def chat(client, origin, model, message):
    result = api(
        client,
        "POST",
        origin + "/inf/v1/chat/completions",
        headers={"x-sandbox": "true"},
        json={
            "model": model,
            "messages": [{"role": "user", "content": message}],
            "max_tokens": 64,
            "stream": False,
        },
    )
    return result["choices"][0]["message"]["content"].strip()


def silence():
    output = io.BytesIO()
    with wave.open(output, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(16000)
        file.writeframes(bytes(3200))
    return output.getvalue()


@contextmanager
def audio_fixture():
    """Only the automated check sees this loopback-only protocol fixture."""
    sample = silence()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.connection.settimeout(3)
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 16384:
                return self.send_error(413)
            body = self.rfile.read(size)
            if (
                self.path == "/v1/audio/transcriptions"
                and sample in body
                and b"fixture-input" in body
            ):
                data = b'{"text":"Audio check"}'
                mime = "application/json"
            elif self.path == "/v1/audio/speech" and json.loads(body) == {
                "input": "Audio check",
                "voice": "alloy",
                "model": "fixture-output",
            }:
                data = sample
                mime = "audio/wav"
            else:
                return self.send_error(400)
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", sample
        finally:
            server.shutdown()
            thread.join()


def check_voice(client, origin, primary):
    with audio_fixture() as (endpoint, sample):
        roles = {
            role: deploy(
                client, "test-" + role, "fixture-" + role, endpoint, "audio_generation"
            )
            for role in ("input", "output")
        }
        api(
            client,
            "POST",
            "/management/model-sets",
            json={
                "name": "Audio routing test",
                "mode": "voice",
                "primary_id": primary,
                "transcription_id": roles["input"],
                "speech_id": roles["output"],
            },
        )
        prefix = origin + "/inf/v1/audio/"
        headers = {"x-sandbox": "true"}
        transcript = api(
            client,
            "POST",
            prefix + "transcriptions",
            headers=headers,
            files={"file": ("sample.wav", sample, "audio/wav")},
            data={"model": "test-input"},
        )
        answer = chat(client, origin, "lab-model", transcript["text"])
        reply = client.post(
            prefix + "speech",
            headers=headers,
            json={"input": answer, "voice": "alloy", "model": "test-output"},
        )
        if (
            reply.status_code != 200
            or reply.content != sample
            or "audio/wav" not in reply.headers.get("content-type", "")
        ):
            raise SystemExit(f"Unexpected audio response ({reply.status_code})")
    print("Verified transcription, chat and speech routes with synthetic audio.")
