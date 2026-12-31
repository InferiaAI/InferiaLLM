"""The integration suite exercises every bundled adapter via the dev extra."""
import os

os.environ.setdefault("INFERIA_COMPUTE_PROVIDERS", "worker,k8s,aws,gcp,azure,nosana")
