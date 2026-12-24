FROM node:22-bookworm-slim AS web
WORKDIR /app
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/index.html web/tsconfig.json web/vite.config.ts ./
COPY web/public/ public/
COPY web/src/ src/
RUN npm run build

FROM python:3.12-slim

WORKDIR /app
COPY server/pyproject.toml server/constraints.txt ./
COPY server/biflok/ biflok/
ARG BIFLOK_ROUTING_EMBEDDINGS=false
RUN if [ "$BIFLOK_ROUTING_EMBEDDINGS" = true ]; then \
      pip install --no-cache-dir -c constraints.txt '.[routing]'; \
    else \
      pip install --no-cache-dir -c constraints.txt .; \
    fi
COPY server/alembic.ini ./
COPY server/migrations/ migrations/
COPY --from=web /app/dist/ web/
COPY ha-integration/ ha-integration/

# The service runs as an unprivileged user, so copied files must stay readable
# regardless of the checkout's umask.
RUN chmod -R a+rX /app

ENV PYTHONDONTWRITEBYTECODE=1
USER 65534:65534
EXPOSE 5992
# The transport cap sits just above the largest socket message any route accepts (Desktop Bee's
# 2 MiB, frames as base64); each route enforces its own smaller cap in code (the bridge 256 KiB),
# so an oversized message gets that route's own refusal instead of a bare 1009 from uvicorn.
CMD ["uvicorn", "biflok.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "5992", "--ws-max-size", "8650752"]
