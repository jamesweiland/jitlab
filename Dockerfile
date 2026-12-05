FROM python:3.13-slim
LABEL org.opencontainers.image.source=https://github.com/jamesweiland/jitlab
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app.py merge_requests.py ./
CMD ["uv", "run", "--no-sync", "python", "app.py"]
