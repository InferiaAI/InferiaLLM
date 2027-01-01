"""Generation and editing via OpenAI-compatible image APIs."""

from functools import partial

from fastapi import HTTPException

from ..pipeline import RequestContext
from ..service import GatewayService
from .media import generate, media_json, media_output


async def _send(ctx: RequestContext, operation: str, uploads: dict) -> dict:
    payload = ctx.adapter.transform_request(ctx.body)
    if uploads and ctx.engine == "openai":
        options = {"data": {k: v for k, v in payload.items() if k not in uploads}, "files": uploads}
    else:
        options = {"json_body": payload}
    response = await GatewayService.call_upstream_raw(
        ctx.endpoint_url,
        ctx.adapter.get_endpoint_path(operation),
        ctx.provider_headers,
        concurrency_key=ctx.concurrency_key,
        resolve_names=ctx.resolve_names,
        **options,
    )
    result = media_json(response)
    items = result.get("data")
    if not isinstance(items, list) or not 0 < len(items) <= payload.get("n", 1):
        raise HTTPException(502, "Image provider returned no valid results")
    for item in items:
        if not isinstance(item, dict):
            raise HTTPException(502, "Invalid image result")
        value = item.pop("b64_json", None) or item.get("url")
        item.pop("url", None)
        item.update(media_output(value, "image"))
    return result


class ImageHandler:
    handle_generation = staticmethod(partial(generate, "image_generation", _send))
    handle_edit = staticmethod(partial(generate, "image_edit", _send))
    handle_variations = staticmethod(partial(generate, "image_variations", _send))
