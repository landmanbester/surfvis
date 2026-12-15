# A named stage lets Dependabot track the uv version used to check uv.lock.
FROM ghcr.io/astral-sh/uv:0.13.9 AS uv

FROM python:3.11-slim

WORKDIR /app
COPY --from=uv /uv /uvx /usr/local/bin/

# xarray-ms is pinned to a commit of its write-support branch.
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

# Cache the locked science and browser dependencies across source changes.
COPY pyproject.toml uv.lock ./
RUN uv export --locked --no-dev --extra full --extra web --no-emit-project --no-header -o /tmp/requirements.txt \
    && uv pip install --system --no-cache -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

COPY README.md LICENSE ./
COPY src/ src/
RUN uv pip install --system --no-cache --no-deps .

CMD ["surfvis", "--help"]
