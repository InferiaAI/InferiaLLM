"""Route-registration guard for the AWS discovery proxy endpoints.

The gateway compute router has prefix /v1, so the registered paths are
/v1/admin/aws/regions and /v1/admin/aws/instance-types.
"""


def test_discovery_routes_registered():
    from api_gateway.app import app
    from starlette.routing import Match
    for path in ("/v1/admin/aws/regions", "/v1/admin/aws/instance-types"):
        scope = {"type": "http", "method": "GET", "path": path}
        assert any(route.matches(scope)[0] is Match.FULL for route in app.routes), path
