"""Exercise real registration, authorization, serving and billing with synthetic outputs."""
import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import socket
import threading
import time

from scripts.smoke.multi_model import chat, deploy, silence
from scripts.smoke.simulator import api

# Color bars and four silent black frames let clients decode actual files
# without adding model weights or FFmpeg to the test environment.
PNG = base64.b64encode(Path(__file__).with_name("bars.png").read_bytes()).decode()
MP4 = base64.b64encode(Path(__file__).with_name("black.mp4").read_bytes()).decode()
SERVICES = {
    "ocr": ("inference", "openai", {"max_page_tokens": 512}),
    "rerank": ("rerank", "openai", {"max_characters": 256, "max_documents": 8}),
    "embedding": ("embedding", "openai", {"max_characters": 128}),
    "speech": ("audio_generation", "speaches", {"max_characters": 128, "voice": "alloy"}),
    "transcription": ("audio_generation", "speaches", {"seconds": 10}),
    "image": ("image_generation", "openai", {"max_characters": 128, "size": "1024x1024"}),
    "video": ("video_generation", "inferia-diffusion", {
        "max_characters": 128, "size": "1280x720", "seconds": 4, "async_jobs": True,
    }),
}


def attachments():
    return [
        {"type": "text", "text": "Check these files"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + PNG}},
        {"type": "video_url", "video_url": {"url": "data:video/mp4;base64," + MP4}},
        {"type": "input_audio", "input_audio": {"format": "wav", "data": base64.b64encode(silence()).decode()}},
    ]


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.connection.settimeout(3)
        size = int(self.headers.get("Content-Length", 0))
        if not 0 < size <= 25 * 1024 * 1024:
            return self.send_error(413)
        body = self.rfile.read(size)
        if self.path == "/v1/audio/transcriptions":
            if b'name="file"' in body and b"lab-transcription" in body:
                return self.reply({"text": "Audio check"})
            return self.send_error(400)
        try:
            data = json.loads(body)
        except ValueError:
            return self.send_error(400)
        if self.path == "/v1/chat/completions" and data["model"] == "lab-candidate" and not data.get("stream"):
            return self.reply({
                "model": "lab-candidate", "choices": [{"message": {"role": "assistant", "content": "Candidate"}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 1, "total_tokens": 13},
            })
        if self.path == "/v1/chat/completions" and data["messages"][0]["content"] == attachments():
            return self.reply({
                "model": data["model"], "choices": [{"message": {"role": "assistant", "content": "Received"}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 1, "total_tokens": 13},
            })
        if self.path == "/v1/chat/completions" and data["model"] == "lab-ocr":
            parts = data["messages"][0]["content"]
            if isinstance(parts, list) and any(part.get("type") == "image_url" for part in parts):
                return self.reply({
                    "model": data["model"],
                    "choices": [{"message": {"role": "assistant", "content": "Test page"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 16, "completion_tokens": 2, "total_tokens": 18},
                })
        if self.path == "/v1/rerank" and data.get("query"):
            # The preview uses word overlap so operators can try their own examples.
            words = set(data["query"].casefold().split())
            scores = [{"index": i, "relevance_score": len(words.intersection(doc.casefold().split()))}
                      for i, doc in enumerate(data["documents"])]
            scores.sort(key=lambda item: item["relevance_score"], reverse=True)
            return self.reply({"results": scores[:data.get("top_n")]})
        if self.path == "/v1/audio/speech" and data.get("voice") == "alloy" and data.get("input"):
            return self.reply(silence())
        if self.path == "/v1/embeddings" and data.get("input"):
            return self.reply({"data": [{"embedding": [0.25, 0.5]}]})
        if self.path == "/v1/images/generations" and data.get("size") and data.get("prompt"):
            return self.reply({"data": [{"b64_json": PNG}]})
        if self.path == "/generate/v1/videos/generations" and str(data.get("seconds")) == "4":
            return self.reply({"status": "queued", "id": "test-clip"})
        self.send_error(400)

    def do_GET(self):
        if self.path == "/generate/v1/videos/test-clip":
            return self.reply({"status": "completed", "data": [{"b64_json": MP4}]})
        self.send_error(404)

    def reply(self, data):
        audio = isinstance(data, bytes)
        body = data if audio else json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav" if audio else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def prepare(stack, client, env, *, check=False):
    server = stack.enter_context(HTTPServer(("127.0.0.1", 0), Fixture))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    stack.callback(thread.join)
    stack.callback(server.shutdown)
    origin = f"http://127.0.0.1:{server.server_port}"
    if check:
        deploy(client, "lab-attachments", "lab-attachments", origin, engine="openai")
        # Reserve an unused loopback port without listening. The distributor
        # must get a connection refusal before its approved spare takes over.
        down = stack.enter_context(socket.socket())
        down.bind(("127.0.0.1", 0))
        offline = deploy(client, "lab-offline", "lab-model", f"http://127.0.0.1:{down.getsockname()[1]}")
        env["INFERIA_SERVING_LAB_OFFLINE"] = api(
            client, "POST", "/management/api-keys",
            json={"name": "preview-offline", "deployment_id": offline},
        )["secret_key"]
        candidate = deploy(client, "lab-candidate", "lab-candidate", origin, engine="openai")
        env["INFERIA_SERVING_LAB_CANDIDATE"] = api(
            client, "POST", "/management/api-keys",
            json={"name": "preview-candidate", "deployment_id": candidate},
        )["secret_key"]
    offers = []
    for task, (kind, engine, limits) in SERVICES.items():
        name = "lab-" + task
        deployment = deploy(client, name, name, origin, kind, engine=engine)
        key = api(client, "POST", "/management/api-keys",
                  json={"name": name, "deployment_id": deployment})
        variable = "INFERIA_SERVING_LAB_" + task.upper()
        env[variable] = key["secret_key"]
        offers.append(dict(id=name, name="Test " + task, task=task, service_key_env=variable,
                           request_micros=1000, country_code="IN", region="lab",
                           public=True, distributor=task == "embedding", **limits))
    return offers


def check_services(client, origin, customer, partner):
    if chat(client, origin, "lab-attachments", attachments()) != "Received":
        raise SystemExit("The model did not receive all three attachments")
    print("Verified inline image, video and audio chat input.")

    def total():
        report = api(client, "GET", "/hosted/admin/report")
        return sum(int(row["amount_micros"]) for row in report["channels"])

    before = total()
    for key, tasks in ((customer, set(SERVICES)), (partner, {"embedding"})):
        headers = {"Authorization": "Bearer " + key}
        listed = api(client, "GET", "/hosted/v1/services", headers=headers)["data"]
        if {entry["task"] for entry in listed} != tasks:
            raise SystemExit("Service access differs from the published catalog")
        for service in listed:
            task, model = service["task"], service["id"]
            if task == "ocr":
                options = {"data": {"model": model}, "files": {"file": ("page.png", base64.b64decode(PNG), "image/png")}}
            elif task == "rerank":
                options = {"json": {"model": model, "query": "shipping", "documents": ["Returns", "Shipping times"], "top_n": 1}}
            elif task == "transcription":
                options = {"data": {"model": model}, "files": {"file": ("test.wav", silence(), "audio/wav")}}
            else:
                field = "prompt" if task in ("image", "video") else "input"
                options = {"json": {"model": model, field: "A red sailboat" if field == "prompt" else "Hello"}}
            route = "/hosted" + service["path"]
            auth = {**headers, "Idempotency-Key": model}
            result = client.post(route, headers=auth, **options)
            if result.status_code != 200 or result.headers.get("X-Hosted-Charge-Micros") != "1000":
                raise SystemExit(f"Incorrect {task} serving or metering ({result.status_code})")
            if task == "ocr":
                valid = result.json() == {"model": model, "text": "Test page", "truncated": False}
            elif task == "rerank":
                valid = result.json()["results"] == [{"index": 1, "relevance_score": 1.0}]
            elif task == "speech":
                valid = result.content == silence()
            elif task == "transcription":
                valid = result.json() == {"text": "Audio check"}
            elif task == "embedding":
                valid = result.json()["data"][0]["embedding"] == [0.25, 0.5]
            else:
                valid = result.json()["data"][0]["b64_json"] == (PNG if task == "image" else MP4)
            if not valid or client.post(route, headers=auth, **options).status_code != 409:
                raise SystemExit(f"Incorrect {task} output or duplicate handling")
    if total() - before != (len(SERVICES) + 1) * 1000:
        raise SystemExit("Service receipts differ from the distributor and customer totals")
    print(f"Verified {len(SERVICES)} fixed-price services, partner isolation, duplicate rejection and charges.")
    before = total()
    check_video_job(client, customer, partner)
    if total() - before != 1000:
        raise SystemExit("Expected one video charge after retry and retrieval")
    print("Verified video job recovery, account isolation and a single charge.")


def check_video_job(client, customer, partner):
    path = "/hosted/v1/videos/jobs"
    headers = {"Authorization": "Bearer " + customer, "Idempotency-Key": "clip-retry"}
    body = {"model": "lab-video", "prompt": "A red sailboat"}
    accounts = api(client, "GET", "/hosted/admin/directory", params={"kind": "customer"})
    owner = next(row for row in accounts["accounts"] if row["email"] == "customer@example.com")
    limit = f"/hosted/admin/accounts/{owner['account_id']}/limit"
    api(client, "PUT", limit, json={"pending_limit": 1})
    job = client.post(path, headers=headers, json=body)
    if job.status_code != 202:
        raise SystemExit(f"Video submission returned {job.status_code}")
    params = {"id": job.json()["id"]}
    retry = client.post(
        "/hosted/v1/embeddings",
        headers={**headers, "Idempotency-Key": "over-limit"},
        json={"model": "lab-embedding", "input": "Test"},
    )
    if retry.status_code != 429 or not retry.headers.get("Retry-After"):
        raise SystemExit("Open video did not protect the account request limit")
    replay = api(client, "POST", path, headers=headers, json=body)
    if replay["id"] != params["id"]:
        raise SystemExit("A submission retry started another job")
    other = client.get(path, headers={"Authorization": "Bearer " + partner}, params=params)
    if other.status_code != 404:
        raise SystemExit("Job visible to another account")
    for _ in range(2):
        time.sleep(2.1)
        result = client.get(path, headers=headers, params=params)
        if (result.status_code != 200 or result.json()["status"] != "completed"
                or result.json()["data"][0]["b64_json"] != MP4):
            raise SystemExit("Could not retrieve the completed video")
    api(client, "PUT", limit, json={"pending_limit": None})
    print("Verified an open video limits other work without blocking a retry or retrieval.")
