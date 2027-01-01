"""Check multi-model wiring on the disposable lab. No model weights are required."""

import io
import wave

from scripts.smoke.simulator import api


def deploy(client, name, model, endpoint, kind="inference", *, engine=None):
    result = api(
        client,
        "POST",
        "/v1/deployment/deploy",
        json={
            "model_name": name,
            "inference_model": model,
            "model_version": "1",
            "engine": engine or ("vllm" if kind == "inference" else "speaches"),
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
    for name in ("lab-model", "lab-echo"):
        if chat(client, origin, name, "Test route") != "Test route":
            raise SystemExit("A comparison route returned the wrong text")
        # Record actual first-token and decode timings for both sides in Usage.
        response = client.post(
            origin + "/inf/v1/chat/completions",
            headers={"x-sandbox": "true"},
            json={
                "model": name,
                "messages": [{"role": "user", "content": "Compare two streaming routes"}],
                "max_tokens": 32,
                "stream": True,
                "stream_options": {"include_usage": True},
            },
        )
        if (response.status_code != 200 or not response.text.rstrip().endswith("data: [DONE]")
                or '"error"' in response.text):
            raise SystemExit("A comparison stream did not finish")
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


def check_voice(client, origin, primary):
    names = api(client, "GET", "/management/deployment-options", params={"kind": "audio_generation"})
    roles = {row["name"]: row["id"] for row in names["items"]}
    sample = silence()
    api(
        client,
        "POST",
        "/management/model-sets",
        json={
            "name": "Audio routing test",
            "mode": "voice",
            "primary_id": primary,
            "transcription_id": roles["lab-transcription"],
            "speech_id": roles["lab-speech"],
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
        data={"model": "lab-transcription"},
    )
    answer = chat(client, origin, "lab-model", transcript["text"])
    reply = client.post(
        prefix + "speech",
        headers=headers,
        json={"input": answer, "voice": "alloy", "model": "lab-speech"},
    )
    if (
        reply.status_code != 200
        or reply.content != sample
        or "audio/wav" not in reply.headers.get("content-type", "")
    ):
        raise SystemExit(f"Unexpected audio response ({reply.status_code})")
    print("Verified transcription, chat and speech routes with synthetic audio.")
