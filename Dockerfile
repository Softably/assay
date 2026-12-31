# Softably Assay CLI image: runs `assay check` against a mounted workspace.
#   docker build -t softably-assay .
#   docker run --rm -v "$PWD:/workspace:ro" softably-assay        # assay check /workspace
#   docker run --rm -v "$PWD:/workspace:ro" softably-assay audit /workspace
FROM python:3.11-slim

LABEL org.opencontainers.image.title="Softably Assay CLI" \
      org.opencontainers.image.description="Softably Assay local code verification CLI" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /src

# Only the files needed to build the package (see .dockerignore).
COPY pyproject.toml README.md LICENSE ./
COPY assay ./assay
RUN pip install . && rm -rf /src

RUN useradd --create-home --uid 10001 assay
USER assay
WORKDIR /workspace

ENTRYPOINT ["assay"]
CMD ["check", "/workspace"]
