FROM node:22-bookworm-slim AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src ./src
RUN npm run build

FROM node:22-bookworm-slim AS lsp-node
RUN npm install --prefix /opt/lsp-ts --no-audit --no-fund typescript@5.8.3 typescript-language-server@4.3.3

FROM docker:28-cli AS docker-cli

FROM python:3.12-slim-bookworm AS python-runtime
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ripgrep \
    && git config --system --add safe.directory /workspaces/project \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN pip install --no-cache-dir uv==0.9.7 \
    && uv sync --locked --extra web --no-dev --no-install-project

FROM python-runtime AS workbench
ENV PATH="/opt/lsp-ts/node_modules/.bin:/app/.venv/bin:$PATH" NODE_PATH="/opt/lsp-ts/node_modules"
COPY --from=lsp-node /usr/local/bin/node /usr/local/bin/node
COPY --from=lsp-node /opt/lsp-ts /opt/lsp-ts
RUN pip install --no-cache-dir basedpyright==1.29.1
COPY src ./src
RUN uv sync --locked --extra web --no-dev --no-editable
COPY --from=frontend /build/dist /app/static
ARG SW_WEB_BUILD_REVISION
ENV SW_WEB_BUILD_REVISION=${SW_WEB_BUILD_REVISION}
ENTRYPOINT ["python", "-m", "stellarweaver.web"]

FROM python-runtime AS verification
RUN uv sync --locked --extra web --no-dev --group verification --no-install-project

FROM workbench AS isolated-worker
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
