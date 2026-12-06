FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:${PATH}"

WORKDIR /app

# Pin the installer so the image build is reproducible.
RUN pip install --no-cache-dir uv==0.13.13

# Dependency layer: manifest + lock only, so source edits do not reinstall deps.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --extra test --no-install-project

# Application source. The project is installed after the copy so the editable
# build can actually see src/ (a common ordering mistake breaks this step).
COPY src ./src
COPY benchmarks ./benchmarks
COPY policies ./policies
COPY tests ./tests

RUN uv sync --frozen --no-dev --extra test \
    && mkdir -p data

EXPOSE 8000

CMD ["uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
