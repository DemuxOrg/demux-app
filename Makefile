# Single entry point for dev commands. Run from the repo root.
.PHONY: kit setup install env db up down restart reset users delete-user wipe logs ps docker-test \
	prod-up prod-down prod-logs \
	migrate migration backend worker frontend gen-api eval-agent lint test

COMPOSE_PROD = docker compose -f docker-compose.prod.yml

install:  ## install dependencies (backend with uv, frontend with pnpm)
	cd backend && uv sync
	cd backend && uv run playwright install chromium
	cd frontend && pnpm install

setup: install  ## install deps and create env files if missing
	[ -f .env ] || cp .env.example .env
	cd backend && uv run python scripts/ensure_keys.py ../.env
	[ -f frontend/.env.local ] || cp frontend/.env.local.example frontend/.env.local
	cd backend && uv run python scripts/ensure_keys.py ../frontend/.env.local BETTER_AUTH_SECRET INTERNAL_API_SECRET@../.env

# ---- Docker stack (only Docker + make needed) ----

env:  ## create .env from .env.example if missing, then fill SECRET_KEY / TOKEN_ENCRYPTION_KEY / BETTER_AUTH_SECRET / INTERNAL_API_SECRET
	@[ -f .env ] || (cp .env.example .env && echo "created .env from .env.example")
	@docker compose build -q backend
	@# The container only reads .env on stdin and prints the updated file, so it never needs
	@# write permission on your host file. .env is replaced only if everything succeeded.
	@docker compose run --rm --no-deps -T backend sh -c \
		'cat > /tmp/demux.env && python scripts/ensure_keys.py /tmp/demux.env >&2 && cat /tmp/demux.env' \
		< .env > .env.new && mv .env.new .env || (rm -f .env.new; exit 1)

up: env  ## build and start everything in Docker (postgres + backend + worker + frontend)
	@# -V: fresh anonymous volumes, so the frontend's node_modules match the rebuilt image
	@# (the named Postgres volume is untouched).
	docker compose up -d --build --wait --renew-anon-volumes
	@echo "frontend: http://localhost:3000   API docs: http://localhost:8000/api/docs"

down:  ## stop everything (keeps the Postgres data volume)
	docker compose down

restart:  ## restart the backend and worker (e.g. after editing .env, agent code or backend deps)
	@# --build: the venv lives in the image, so a new dependency in uv.lock needs a rebuild
	@# (cached and quick when uv.lock is unchanged; the source itself is bind-mounted).
	docker compose up -d --build --force-recreate --wait backend worker

reset:  ## stop everything and delete the Postgres data volume
	docker compose down -v

# ---- Dev data (local Postgres container; never the production stack) ----
# Accounts cascade: deleting a user deletes their sessions, password, workspaces and runs.
PSQL = docker compose exec -T postgres sh -c 'psql -v ON_ERROR_STOP=1 -U "$$POSTGRES_USER" -d "$$POSTGRES_DB" "$$@"' psql

users:  ## list dev accounts and the inboxes (Gmail / Outlook) their workspaces read
	@echo "SELECT u.email, u.first_name, u.last_name, u.email_verified AS verified, coalesce(string_agg(c.provider || ':' || c.email || CASE WHEN c.workspace_id IS NULL THEN ' (next)' ELSE '' END, ', ' ORDER BY c.created_at), '-') AS inboxes, u.created_at::date AS created FROM users u LEFT JOIN mail_connections c ON c.user_id = u.id GROUP BY u.id ORDER BY u.created_at;" | $(PSQL)

delete-user:  ## delete one dev account and all its data: make delete-user email=a@b.com
	@[ -n "$(email)" ] || (echo 'usage: make delete-user email=a@b.com'; exit 1)
	@echo "DELETE FROM auth_verifications WHERE identifier ILIKE '%' || :'email'; DELETE FROM users WHERE lower(email) = lower(:'email') RETURNING email AS deleted;" \
		| $(PSQL) -v email='$(email)'

wipe:  ## delete every account and workspace, keep the schema (asks first)
	@printf "Delete ALL accounts and workspaces in the local dev database? Type yes: "; \
		read ok; [ "$$ok" = yes ] || (echo "Cancelled."; exit 1)
	@echo "TRUNCATE users, auth_verifications CASCADE;" | $(PSQL)
	@echo "Done. Sign up again at http://localhost:3000/login"

logs:  ## follow logs of every service (make logs s=worker for one)
	docker compose logs -f --tail=100 $(s)

ps:  ## show the state of every service
	docker compose ps

docker-test:  ## run the backend test suite inside the backend container (stack must be up)
	docker compose exec -e ENV=test -e GOOGLE_CLIENT_ID=test-client -e GOOGLE_CLIENT_SECRET=test-secret \
		backend python -m pytest $(ARGS)

db:  ## start Postgres only (also creates demux_test on first run)
	docker compose up -d --wait postgres

prod-up: env  ## build and start the production-like stack (docker-compose.prod.yml)
	GIT_SHA=$$(git rev-parse HEAD 2>/dev/null) GIT_BRANCH=$$(git rev-parse --abbrev-ref HEAD 2>/dev/null) \
		$(COMPOSE_PROD) up -d --build --wait

prod-down:  ## stop the production-like stack (keeps its data volume)
	$(COMPOSE_PROD) down

prod-logs:  ## follow logs of the production-like stack
	$(COMPOSE_PROD) logs -f --tail=100 $(s)

# ---- Native dev (uv + pnpm on your machine; Postgres via make db) ----

migrate:  ## apply migrations
	cd backend && uv run alembic upgrade head

migration:  ## create a migration: make migration m="message"
	cd backend && uv run alembic revision --autogenerate -m "$(m)"

backend:  ## API on :8000 (native dev; use make up for the Docker stack)
	cd backend && uv run uvicorn app.main:app --reload --port 8000

worker:  ## agent worker: runs builds/edits/syncs, schedules syncs
	cd backend && uv run python -m app.worker

frontend:  ## web app on :3000
	cd frontend && pnpm dev --port 3000

gen-api:  ## regenerate frontend API types (backend must be running)
	cd frontend && pnpm gen:api

kit:  ## build the component kit inlined into generated apps (app-kit/ → backend/app/agent/kit/)
	cd app-kit && pnpm install --frozen-lockfile && pnpm build

eval-agent:  ## run the agent evals from the CLI (costs money): make eval-agent ARGS="--scenario 01 --concurrency 3". From the UI: /admin/evals
	cd backend && uv run python -m eval.agent $(ARGS)

lint:
	cd backend && uv run ruff check . && uv run ruff format --check .
	cd frontend && pnpm lint && pnpm exec next typegen && pnpm exec tsc --noEmit

test:
	cd backend && uv run pytest
