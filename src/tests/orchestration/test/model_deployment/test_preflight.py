"""Tests for deployment preflight model accessibility check."""

import pytest
from unittest.mock import AsyncMock, patch, MagicMock

from orchestration.models.model_deployment.preflight import (
    check_model_accessibility,
    check_model_format,
    reranker_error,
    check_ollama_model_exists,
    check_vram_fit,
    check_pipeline_compatibility,
    check_duplicate_deployment,
    check_context_length,
    ENGINES_WITH_OWN_REGISTRY,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("files, error", [
    (["model.safetensors"], None),
    (["pytorch_model.bin"], None),
    (["model-00001-of-00002.safetensors", "model-00002-of-00002.safetensors"], None),
    (["model-00001-of-00002.safetensors"], "Missing weight shards"),
    (["model-00002-of-00001.bin"], "Inconsistent"),
    (["model-00001-of-00002.bin", "model-00002-of-00003.bin"], "Inconsistent"),
    (["model-1-of-999999999.bin"], "Missing weight shards"),
    (["model.gguf"], "GGUF"),
    (["adapter_model.safetensors", "training_args.bin"], "base model"),
    (["other/model.safetensors"], "No model weights"),
])
async def test_snapshot_files_checked_without_a_second_fetch(files, error):
    info = {"siblings": [{"rfilename": name} for name in ["config.json", *files]]}
    with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient") as client:
        result = await check_model_format("org/model", "vllm", hf_info=info)
    client.assert_not_called()
    assert not result.skipped
    assert result.compatible is (error is None)
    if error:
        assert error in result.error


@pytest.mark.asyncio
async def test_model_format_rejects_another_commit():
    result = await check_model_format(
        "org/model", "vllm", hf_info={"sha": "a" * 40}, revision="b" * 40
    )
    assert not result.compatible and "revision" in result.error


@pytest.mark.parametrize("engine, task, tag, compatible", [
    ("vllm", "inference", "image-text-to-text", True),
    ("vllm", "inference", "audio-text-to-text", True),
    ("vllm", "inference", "automatic-speech-recognition", False),
    ("vllm", "embedding", "feature-extraction", True),
    ("vllm", "embedding", "text-generation", False),
    ("vllm", "rerank", "text-classification", True),
    ("vllm", "rerank", "text-ranking", True),
    ("vllm", "rerank", "text-generation", False),
    ("vllm", "rerank", "feature-extraction", False),
    ("vllm", "inference", "text-classification", False),
    ("infinity", "rerank", "text-classification", False),
    ("vllm", "audio_generation", "automatic-speech-recognition", True),
    ("vllm", "audio_generation", "text-to-speech", False),
    ("vllm", "image_generation", "text-to-image", False),
    ("vllm-omni", "image_generation", "text-to-image", True),
    ("vllm-omni", "video_generation", "text-to-video", True),
    ("vllm-omni", "audio_generation", "text-to-speech", True),
    ("vllm-omni", "audio_generation", "automatic-speech-recognition", False),
    ("vllm-omni", "embedding", "feature-extraction", False),
    ("inferia-diffusion", "image_generation", "text-to-image", True),
    ("inferia-diffusion", "video_generation", "text-to-video", True),
    ("inferia-diffusion", "video_generation", "text-to-image", False),
])
def test_task_and_model_must_match(engine, task, tag, compatible):
    result = check_pipeline_compatibility({"pipeline_tag": tag}, engine, task)
    assert result.compatible is compatible
    assert not result.skipped


def _mock_client(status_code=200, side_effect=None):
    """Helper to create a mocked httpx.AsyncClient."""
    mock_resp = MagicMock()
    mock_resp.status_code = status_code

    client_instance = AsyncMock()
    if side_effect:
        client_instance.head = AsyncMock(side_effect=side_effect)
    else:
        client_instance.head = AsyncMock(return_value=mock_resp)
    client_instance.__aenter__ = AsyncMock(return_value=client_instance)
    client_instance.__aexit__ = AsyncMock(return_value=False)
    return client_instance


class TestCheckModelAccessibility:

    @pytest.mark.asyncio
    async def test_public_model_returns_accessible(self):
        with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient", return_value=_mock_client(200)):
            result = await check_model_accessibility("meta-llama/Llama-3.1-8B")
            assert result.accessible is True
            assert result.needs_token is False
            assert result.error is None

    @pytest.mark.asyncio
    async def test_gated_model_without_token_needs_token(self):
        with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient", return_value=_mock_client(401)):
            result = await check_model_accessibility("meta-llama/Llama-3.1-8B")
            assert result.accessible is False
            assert result.needs_token is True

    @pytest.mark.asyncio
    async def test_gated_model_with_valid_token_accessible(self):
        with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient", return_value=_mock_client(200)):
            result = await check_model_accessibility("meta-llama/Llama-3.1-8B", hf_token="hf_valid")
            assert result.accessible is True
            assert result.needs_token is False

    @pytest.mark.asyncio
    async def test_gated_model_with_bad_token_no_needs_token(self):
        with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient", return_value=_mock_client(403)):
            result = await check_model_accessibility("meta-llama/Llama-3.1-8B", hf_token="hf_bad")
            assert result.accessible is False
            assert result.needs_token is False
            assert "token provided but" in result.error

    @pytest.mark.asyncio
    async def test_nonexistent_model_not_found(self):
        with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient", return_value=_mock_client(404)):
            result = await check_model_accessibility("nonexistent/model-xyz")
            assert result.accessible is False
            assert result.needs_token is False
            assert "not found" in result.error.lower()

    @pytest.mark.asyncio
    async def test_connection_error_fails_open(self):
        with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient", return_value=_mock_client(side_effect=Exception("Connection refused"))):
            result = await check_model_accessibility("some/model")
            assert result.accessible is True
            assert result.skipped is True


def _mock_get_client(status_code=200, json_data=None, side_effect=None):
    """Helper for GET-based mocks (format check uses GET)."""
    mock_resp = MagicMock()
    mock_resp.status_code = status_code
    mock_resp.json = MagicMock(return_value=json_data or {})

    client_instance = AsyncMock()
    if side_effect:
        client_instance.get = AsyncMock(side_effect=side_effect)
    else:
        client_instance.get = AsyncMock(return_value=mock_resp)
    client_instance.__aenter__ = AsyncMock(return_value=client_instance)
    client_instance.__aexit__ = AsyncMock(return_value=False)
    return client_instance


@pytest.mark.asyncio
@pytest.mark.parametrize("changes, allowed", [
    ({"num_labels": 1}, True),
    ({"id2label": {"0": "score"}}, True),
    ({"num_labels": 2}, False),
    ({"id2label": {"0": "a", "1": "b"}, "num_labels": 1}, False),
    ({"num_labels": True}, False),
    ({"architectures": ["Qwen3ForCausalLM"], "num_labels": 1}, False),
    ({}, False),
])
async def test_rerank_requires_one_score_from_a_cross_encoder(changes, allowed):
    config = {"architectures": ["XLMRobertaForSequenceClassification"], **changes}
    client = _mock_get_client(json_data=config)
    pin = "a" * 40
    with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient", return_value=client):
        error = await reranker_error("org/model", "secret", revision=pin)
    assert (error is None) is allowed
    client.get.assert_awaited_once_with(
        f"https://huggingface.co/org/model/resolve/{pin}/config.json",
        headers={"Authorization": "Bearer secret"},
    )


@pytest.mark.asyncio
async def test_offline_rerank_checks_the_exact_revision_without_network(tmp_path, monkeypatch):
    from orchestration.models.model_cache import deps
    from orchestration.models.model_cache.paths import CachePaths
    from orchestration.models.model_deployment import deployment_server as ds

    paths = CachePaths(str(tmp_path))
    monkeypatch.setattr(deps, "egress_allowed", lambda: False)
    monkeypatch.setattr(deps, "get", {"paths": paths}.get)
    pin = "a" * 40
    snapshot = paths.hf_dir("org/model", pin)
    snapshot.mkdir(parents=True)
    request = ds.PreflightRequest(model_id="org/model", model_type="rerank", engine="vllm", revision=pin)
    with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient") as network:
        assert not (await ds.deployment_preflight(request)).ready
        config = snapshot / "config.json"
        config.write_text('{"architectures":["BertForSequenceClassification"], "num_labels":1}')
        assert (await ds.deployment_preflight(request)).ready
        assert await reranker_error("org/model", revision="b" * 40)
        config.write_text('{"architectures":["BertForSequenceClassification"], "num_labels":3}')
        assert not (await ds.deployment_preflight(request)).ready
        network.assert_not_called()


class TestCheckModelFormat:

    @pytest.mark.asyncio
    async def test_vllm_with_config_json_is_compatible(self):
        data = {"siblings": [{"rfilename": "config.json"}, {"rfilename": "model.safetensors"}]}
        with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient", return_value=_mock_get_client(200, data)):
            result = await check_model_format("org/model", "vllm")
            assert result.compatible is True
            assert result.has_config_json is True

    @pytest.mark.asyncio
    async def test_vllm_gguf_only_is_incompatible(self):
        data = {"siblings": [{"rfilename": "model-q4.gguf"}, {"rfilename": "README.md"}]}
        with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient", return_value=_mock_get_client(200, data)):
            result = await check_model_format("org/model", "vllm")
            assert result.compatible is False
            assert result.has_gguf is True
            assert "GGUF" in result.error
            assert "Ollama" in result.error

    @pytest.mark.asyncio
    async def test_vllm_no_config_no_gguf_is_incompatible(self):
        data = {"siblings": [{"rfilename": "README.md"}]}
        with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient", return_value=_mock_get_client(200, data)):
            result = await check_model_format("org/model", "vllm")
            assert result.compatible is False
            assert "config.json" in result.error

    @pytest.mark.asyncio
    async def test_ollama_skips_format_check(self):
        result = await check_model_format("org/model", "ollama")
        assert result.compatible is True
        assert result.skipped is True

    @pytest.mark.asyncio
    async def test_connection_error_fails_open(self):
        with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient", return_value=_mock_get_client(side_effect=Exception("timeout"))):
            result = await check_model_format("org/model", "vllm")
            assert result.compatible is True
            assert result.skipped is True


class TestCheckVRAMFit:

    def test_small_model_fits(self):
        """8B model (~20GB) fits in 1x 24GB GPU."""
        hf_info = {"safetensors": {"parameters": {"BF16": 8_000_000_000}}}
        result = check_vram_fit(hf_info, gpu_per_replica=1, gpu_vram_gb=24)
        assert result.ok is True
        assert result.estimated_vram_gb > 0

    def test_large_model_does_not_fit(self):
        """70B model (~175GB) does NOT fit in 1x 24GB GPU."""
        hf_info = {"safetensors": {"parameters": {"BF16": 70_000_000_000}}}
        result = check_vram_fit(hf_info, gpu_per_replica=1, gpu_vram_gb=24)
        assert result.ok is False
        assert "requires" in result.error

    def test_large_model_fits_with_multiple_gpus(self):
        """70B model fits in 8x 24GB = 192GB."""
        hf_info = {"safetensors": {"parameters": {"BF16": 70_000_000_000}}}
        result = check_vram_fit(hf_info, gpu_per_replica=8, gpu_vram_gb=24)
        assert result.ok is True

    def test_no_param_info_skips(self):
        """Missing safetensors info should skip, not fail."""
        hf_info = {"safetensors": {"parameters": {}}}
        result = check_vram_fit(hf_info, gpu_per_replica=1)
        assert result.ok is True
        assert result.skipped is True

    def test_zero_gpus_skips(self):
        """Embedding models with gpu_per_replica=0 should skip VRAM check."""
        hf_info = {"safetensors": {"parameters": {"F32": 33_360_000}}}
        result = check_vram_fit(hf_info, gpu_per_replica=0, gpu_vram_gb=24)
        assert result.ok is True
        assert result.skipped is True

    def test_none_hf_info_skips(self):
        result = check_vram_fit(None)
        assert result.ok is True
        assert result.skipped is True

    def test_an_unknown_gpu_reports_rather_than_blocks(self):
        """Assuming a GPU size refused models that fit the real one: a 27B
        model was rejected on a 48 GB card because nothing said how big the
        card was."""
        hf_info = {"safetensors": {"parameters": {"BF16": 27_000_000_000}}}

        result = check_vram_fit(hf_info, gpu_per_replica=1)

        assert result.ok is True
        assert result.gpu_unknown is True
        assert result.estimated_vram_gb > 0, "the estimate is still reported"

    def test_a_known_gpu_still_blocks_a_model_that_cannot_fit(self):
        hf_info = {"safetensors": {"parameters": {"BF16": 70_000_000_000}}}

        result = check_vram_fit(hf_info, gpu_per_replica=1, gpu_vram_gb=24)

        assert result.ok is False
        assert result.gpu_unknown is False

    def test_an_fp8_model_is_priced_at_one_byte_per_weight(self):
        """Real dtype counts from HuggingFace for Qwen3-32B-FP8. At a flat
        2 bytes it estimates 76 GB and does not fit an 80 GB card with KV
        cache; the weights are really ~34 GB."""
        hf_info = {
            "safetensors": {
                "parameters": {"F8_E4M3": 31_205_621_760, "BF16": 1_558_406_144},
            },
        }

        result = check_vram_fit(hf_info, gpu_per_replica=1, gpu_vram_gb=48)

        assert result.ok is True
        assert 35 < result.estimated_vram_gb < 50, result.estimated_vram_gb

    def test_an_awq_model_is_priced_at_its_quantized_bits(self):
        """Real dtype counts for Qwen2.5-32B-Instruct-AWQ: 4-bit weights are
        reported as I32, so the count is logical, not a byte count."""
        hf_info = {
            "config": {"quantization_config": {"bits": 4}},
            "safetensors": {
                "parameters": {"I32": 31_205_621_760, "F16": 1_558_254_592},
            },
        }

        result = check_vram_fit(hf_info, gpu_per_replica=1, gpu_vram_gb=48)

        assert result.ok is True
        assert 15 < result.estimated_vram_gb < 30, result.estimated_vram_gb


class TestCheckPipelineCompatibility:

    def test_text_gen_model_with_vllm_compatible(self):
        hf_info = {"pipeline_tag": "text-generation"}
        result = check_pipeline_compatibility(hf_info, "vllm")
        assert result.compatible is True

    def test_embedding_model_with_vllm_incompatible(self):
        hf_info = {"pipeline_tag": "feature-extraction"}
        result = check_pipeline_compatibility(hf_info, "vllm")
        assert result.compatible is False
        assert "embeddings" in result.error.lower()

    def test_embedding_model_with_tei_compatible(self):
        hf_info = {"pipeline_tag": "feature-extraction"}
        result = check_pipeline_compatibility(hf_info, "tei")
        assert result.compatible is True

    def test_text_gen_model_with_tei_incompatible(self):
        hf_info = {"pipeline_tag": "text-generation"}
        result = check_pipeline_compatibility(hf_info, "tei")
        assert result.compatible is False

    def test_no_pipeline_tag_skips(self):
        hf_info = {"pipeline_tag": None}
        result = check_pipeline_compatibility(hf_info, "vllm")
        assert result.compatible is True
        assert result.skipped is True

    def test_unknown_engine_skips(self):
        hf_info = {"pipeline_tag": "text-generation"}
        result = check_pipeline_compatibility(hf_info, "some-custom-engine")
        assert result.compatible is True
        assert result.skipped is True


class TestCheckContextLength:

    def test_within_limits_passes(self):
        hf_info = {"config": {"max_position_embeddings": 8192}}
        result = check_context_length(hf_info, max_model_len=4096)
        assert result.ok is True

    def test_exceeds_limit_fails(self):
        hf_info = {"config": {"max_position_embeddings": 4096}}
        result = check_context_length(hf_info, max_model_len=8192)
        assert result.ok is False
        assert "exceeds" in result.error

    def test_no_config_skips(self):
        hf_info = {"config": {}}
        result = check_context_length(hf_info, max_model_len=4096)
        assert result.ok is True
        assert result.skipped is True

    def test_no_max_model_len_skips(self):
        hf_info = {"config": {"max_position_embeddings": 8192}}
        result = check_context_length(hf_info, max_model_len=None)
        assert result.ok is True
        assert result.skipped is True


class TestCheckDuplicateDeployment:

    @pytest.mark.asyncio
    async def test_no_duplicate_passes(self):
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value=None)
        mock_pool = AsyncMock()
        mock_pool.acquire = MagicMock(return_value=AsyncMock(__aenter__=AsyncMock(return_value=mock_conn), __aexit__=AsyncMock(return_value=False)))
        result = await check_duplicate_deployment("org/model", "pool-1", mock_pool)
        assert result.ok is True

    @pytest.mark.asyncio
    async def test_existing_deployment_fails(self):
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value={"deployment_id": "dep-123"})
        mock_pool = AsyncMock()
        mock_pool.acquire = MagicMock(return_value=AsyncMock(__aenter__=AsyncMock(return_value=mock_conn), __aexit__=AsyncMock(return_value=False)))
        result = await check_duplicate_deployment("org/model", "pool-1", mock_pool)
        assert result.ok is False
        assert "already has" in result.error

    @pytest.mark.asyncio
    async def test_external_pool_id_skips(self):
        result = await check_duplicate_deployment("org/model", "00000000-0000-0000-0000-000000000000", None)
        assert result.ok is True
        assert result.skipped is True


class TestEnginesWithOwnRegistry:
    """Engines like ollama use model:tag format, not HF org/model."""

    def test_ollama_is_in_own_registry(self):
        assert "ollama" in ENGINES_WITH_OWN_REGISTRY

    def test_localai_is_in_own_registry(self):
        assert "localai" in ENGINES_WITH_OWN_REGISTRY

    def test_vllm_is_not_in_own_registry(self):
        assert "vllm" not in ENGINES_WITH_OWN_REGISTRY

    @pytest.mark.asyncio
    async def test_ollama_model_id_not_sent_to_hf(self):
        """Ollama model IDs like 'llama3:8b' should NOT be checked against HF API."""
        result = await check_model_format("llama3:8b", "ollama")
        assert result.compatible is True
        assert result.skipped is True


def _mock_head_client(status_code=200, side_effect=None):
    """Helper for HEAD-based mocks with follow_redirects."""
    mock_resp = MagicMock()
    mock_resp.status_code = status_code

    client_instance = AsyncMock()
    if side_effect:
        client_instance.head = AsyncMock(side_effect=side_effect)
    else:
        client_instance.head = AsyncMock(return_value=mock_resp)
    client_instance.__aenter__ = AsyncMock(return_value=client_instance)
    client_instance.__aexit__ = AsyncMock(return_value=False)
    return client_instance


class TestCheckOllamaModelExists:

    @pytest.mark.asyncio
    async def test_existing_model_returns_accessible(self):
        with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient", return_value=_mock_head_client(200)):
            result = await check_ollama_model_exists("llama3:8b")
            assert result.accessible is True

    @pytest.mark.asyncio
    async def test_nonexistent_model_returns_not_found(self):
        with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient", return_value=_mock_head_client(404)):
            result = await check_ollama_model_exists("nonexistent-model-xyz")
            assert result.accessible is False
            assert "not found" in result.error.lower()

    @pytest.mark.asyncio
    async def test_model_without_tag(self):
        with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient", return_value=_mock_head_client(200)):
            result = await check_ollama_model_exists("llama3")
            assert result.accessible is True

    @pytest.mark.asyncio
    async def test_namespaced_model(self):
        """Namespaced models like 'mannix/model' use a different URL path."""
        with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient", return_value=_mock_head_client(200)) as mock_cls:
            result = await check_ollama_model_exists("mannix/llama3.1-8b")
            assert result.accessible is True
            # Verify URL doesn't use /library/ for namespaced models
            call_args = mock_cls.return_value.head.call_args[0][0]
            assert "/library/" not in call_args
            assert "mannix/llama3.1-8b" in call_args

    @pytest.mark.asyncio
    async def test_connection_error_fails_open(self):
        with patch("orchestration.models.model_deployment.preflight.httpx.AsyncClient", return_value=_mock_head_client(side_effect=Exception("timeout"))):
            result = await check_ollama_model_exists("llama3")
            assert result.accessible is True
            assert result.skipped is True

    @pytest.mark.asyncio
    async def test_empty_model_id_skips(self):
        result = await check_ollama_model_exists("")
        assert result.accessible is True
        assert result.skipped is True
