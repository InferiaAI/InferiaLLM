"""The integration suite exercises every bundled adapter with the dev extra and workspace packages."""
import os

os.environ.setdefault("INFERIA_COMPUTE_PROVIDERS", "worker,k8s,aws,gcp,azure,nosana")
