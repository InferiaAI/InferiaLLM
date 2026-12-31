"""Tests for background inference log persistence (#95).

Verifies that _persist_log_background creates its own DB session
instead of using the request-scoped one (which FastAPI closes
before the background task executes).
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from api_gateway.models import InferenceLogCreate


def _make_log_data(**overrides):
    defaults = dict(
        deployment_id="dep-1",
        user_id="user-1",
        ip_address="1.2.3.4",
        model="gpt-4",
        request_payload={"messages": [{"role": "user", "content": "hi"}]},
        latency_ms=100,
        ttft_ms=20,
        tokens_per_second=50.0,
        prompt_tokens=5,
        completion_tokens=10,
        total_tokens=15,
        status_code=200,
        error_message=None,
        is_streaming=False,
        applied_policies=["rate_limit"],
    )
    defaults.update(overrides)
    return InferenceLogCreate(**defaults)


class TestPersistLogBackground:
    @pytest.mark.asyncio
    async def test_creates_own_session(self):
        """Background task must create its own AsyncSessionLocal, not reuse caller's."""
        from api_gateway.gateway.router import _persist_log_background

        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=None)

        with patch(
            "api_gateway.db.database.AsyncSessionLocal",
            return_value=mock_session,
        ) as factory:
            await _persist_log_background(_make_log_data(), "log-123")

        factory.assert_called_once()
        mock_session.add.assert_called_once()
        mock_session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_does_not_accept_db_parameter(self):
        """Function signature must NOT accept a db parameter."""
        from api_gateway.gateway.router import _persist_log_background
        import inspect

        sig = inspect.signature(_persist_log_background)
        param_names = list(sig.parameters.keys())
        assert "db" not in param_names

    @pytest.mark.asyncio
    async def test_swallows_db_errors(self):
        """DB errors must be caught, not propagated to the caller."""
        from api_gateway.gateway.router import _persist_log_background

        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=None)
        mock_session.commit.side_effect = Exception("connection closed")

        with patch(
            "api_gateway.db.database.AsyncSessionLocal",
            return_value=mock_session,
        ):
            # Should NOT raise
            await _persist_log_background(_make_log_data(), "log-err")

    @pytest.mark.asyncio
    async def test_encrypts_payload_when_available(self):
        """Payload should be encrypted when encryption service is available."""
        from api_gateway.gateway import router

        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=None)

        added_obj = None

        def capture_add(obj):
            nonlocal added_obj
            added_obj = obj

        mock_session.add = capture_add

        mock_enc = MagicMock()
        mock_enc.encrypt.return_value = "encrypted_blob"
        mock_session.scalars.return_value = ["dep-1"]

        orig_available = router.encryption_available
        orig_service = router.encryption_service
        try:
            router.encryption_available = True
            router.encryption_service = mock_enc

            with patch(
                "api_gateway.db.database.AsyncSessionLocal",
                return_value=mock_session,
            ):
                await router._persist_log_background(
                    _make_log_data(), "log-enc"
                )
        finally:
            router.encryption_available = orig_available
            router.encryption_service = orig_service

        assert added_obj is not None
        assert added_obj.request_payload["encrypted"] is True
        mock_enc.encrypt.assert_called_once()

    @pytest.mark.asyncio
    async def test_handles_none_payload(self):
        """None payload should be stored as None."""
        from api_gateway.gateway.router import _persist_log_background

        mock_session = AsyncMock()
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=None)

        added_obj = None

        def capture_add(obj):
            nonlocal added_obj
            added_obj = obj

        mock_session.add = capture_add

        with patch(
            "api_gateway.db.database.AsyncSessionLocal",
            return_value=mock_session,
        ):
            await _persist_log_background(
                _make_log_data(request_payload=None), "log-nil"
            )

        assert added_obj is not None
        assert added_obj.request_payload is None


class TestCreateInferenceLogEndpoint:
    @pytest.mark.asyncio
    async def test_endpoint_does_not_inject_db_into_background_task(self):
        """The endpoint must not pass db to background task."""
        from api_gateway.gateway.router import create_inference_log
        import inspect

        sig = inspect.signature(create_inference_log)
        param_names = list(sig.parameters.keys())
        # Endpoint should NOT have a db dependency anymore
        assert "db" not in param_names

    @pytest.mark.asyncio
    async def test_endpoint_returns_log_id(self):
        """Endpoint should return ok status and a log_id."""
        from api_gateway.gateway.router import create_inference_log
        from fastapi import BackgroundTasks

        bg = BackgroundTasks()
        result = await create_inference_log(
            log_data=_make_log_data(),
            background_tasks=bg,
        )

        assert result["status"] == "ok"
        assert "log_id" in result
        assert len(result["log_id"]) == 36  # UUID length


@pytest.mark.asyncio
async def test_the_request_id_is_stored_on_the_row():
    from api_gateway.gateway.router import _persist_log_background

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=None)
    added = []
    mock_session.add = added.append

    with patch("api_gateway.db.database.AsyncSessionLocal", return_value=mock_session):
        await _persist_log_background(_make_log_data(request_id="trace-42"), "log-rid")
        await _persist_log_background(_make_log_data(), "log-no-rid")

    assert [row.request_id for row in added] == ["trace-42", None]


def test_no_plaintext_fallback_when_encryption_is_unavailable(monkeypatch):
    from api_gateway.gateway import router

    monkeypatch.setattr(router, "encryption_available", False)
    record = router.prepare_inference_log(_make_log_data(), "redacted")
    assert record.request_payload is None
    assert record.total_tokens == 15


def test_client_ip_protected_on_ingestion_and_before_shared_write(monkeypatch):
    from api_gateway.gateway.router import prepare_inference_log
    from api_gateway.schemas.logging import AuditLogCreate

    monkeypatch.setenv("INFERIA_LOG_CLIENT_IPS", "true")
    captured = _make_log_data(request_payload=None)
    assert prepare_inference_log(captured, "enabled").ip_address == "1.2.3.4"
    monkeypatch.delenv("INFERIA_LOG_CLIENT_IPS")
    assert _make_log_data().ip_address is None
    row = prepare_inference_log(captured, "queued")
    assert row.ip_address is None
    assert row.total_tokens == 15
    audit = AuditLogCreate(action="user.login", ip_address="1.2.3.4")
    assert audit.ip_address == "1.2.3.4"
