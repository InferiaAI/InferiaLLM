# InferiaLLM Makefile

.PHONY: setup start test clean docker-build-unified docker-up-unified docker-down docker-clean

# Setup the project: generate .env, bring up the stack, verify health + routing
setup:
	@./setup.sh

# Start the API services using the installed CLI
start:
	@echo "Starting InferiaLLM API..."
	inferiallm start

# Run tests
test:
	pytest

# Clean up
clean:
	rm -rf .venv
	find . -type d -name "__pycache__" -exec rm -rf {} +

# ==========================================
# Docker Commands
# ==========================================

# There is ONE canonical compose: the root ./docker-compose.yml (project:
# deploy) — app + postgres + redis. Topology and port
# variants are env-driven on this single file (see .env: APP_PORT, HTTP_PORT,
# GRPC_PORT, DEPIN_SIDECAR_PORT, and the AUTH_PROVIDER / EXTERNAL_AUTH_* block
# for external SSO). There is no separate split / localhost / SSO compose.
DOCKER_COMPOSE = docker compose -f docker-compose.yml

# Build images
docker-build-unified:
	$(DOCKER_COMPOSE) build

# Run services
docker-up-unified:
	$(DOCKER_COMPOSE) up -d

# Stop services
docker-down:
	$(DOCKER_COMPOSE) down

# Clean up docker (volumes, orphans)
docker-clean:
	$(DOCKER_COMPOSE) down -v --remove-orphans

.PHONY: smoke-local smoke-site

smoke-local:  ## Run the disposable lab after following docs/operations/simulation.md
	@test -x .venv/bin/inferiallm && test -s apps/dashboard/dist/index.html || \
		{ echo 'Prepare the Python environment and dashboard in docs/operations/simulation.md first.' >&2; exit 1; }
	.venv/bin/python -u -m scripts.smoke.lab --check-preview

smoke-site:  ## Check an existing deployment as described in docs/operations/site.md
	@test -x .venv/bin/python || { echo 'Prepare the Python environment in CONTRIBUTING.md first.' >&2; exit 1; }
	@test -n "$$SMOKE_ORIGIN" && test -n "$$SMOKE_MODEL" && test -n "$$INFERIA_API_KEY" || \
		{ echo 'Set SMOKE_ORIGIN, SMOKE_MODEL and INFERIA_API_KEY. See docs/operations/site.md.' >&2; exit 1; }
	@.venv/bin/python -m scripts.smoke.site --origin="$$SMOKE_ORIGIN" --model="$$SMOKE_MODEL"
