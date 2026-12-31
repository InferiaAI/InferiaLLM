"""Release reported by the InferiaLLM services."""

from importlib.metadata import PackageNotFoundError, version

try:
    APP_VERSION = version("inferiallm")
except PackageNotFoundError:
    APP_VERSION = "0+local"  # Running directly from an uninstalled checkout.
