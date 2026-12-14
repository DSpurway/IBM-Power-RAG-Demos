# Multi-stage build for RAG Backend Service with OpenSearch
# NOTE: uses python:3.12-slim (Debian) not UBI9 — avoids Quay CDN IPv6 issue
#       on TechZone pok-systems VMs. Path: /usr/local/lib/python3.12/site-packages
FROM python:3.12-slim AS builder

# Install system dependencies required for building Python packages
# (apt over https: plain http to deb.debian.org fails from rootless containers on the Spyre LPAR)
RUN sed -i 's#http://deb.debian.org#https://deb.debian.org#g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || true; \
    apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    g++ \
    git \
    make \
    python3-dev \
    libopenblas-dev \
    liblcms2-dev \
    libfreetype6-dev \
    libjpeg62-turbo-dev \
    && rm -rf /var/lib/apt/lists/*

# Create app directory
WORKDIR /app

# Copy requirements first for better caching
COPY requirements.txt .

# Install Python dependencies
# Use IBM Power-optimized wheels where available for better performance
RUN pip install --no-cache-dir --upgrade pip setuptools wheel && \
    pip install --no-cache-dir --prefer-binary \
        torch==2.9.1 \
        torchvision==0.24.1 \
        "sentence-transformers<6" \
        transformers \
        lxml \
        numpy \
        --extra-index-url=https://wheels.developerfirst.ibm.com/ppc64le/linux/+simple/ && \
    grep -Ev "^(torch|torchvision|sentence-transformers|transformers|huggingface-hub|tokenizers|lxml|numpy)" requirements.txt > requirements-base.txt && \
    pip install --no-cache-dir --prefer-binary -r requirements-base.txt \
        --extra-index-url=https://wheels.developerfirst.ibm.com/ppc64le/linux/+simple/ && \
    mkdir -p /app/docling-models

# Copy application code
COPY app.py .
COPY web_scraper.py .
COPY docling_config.py .
COPY token_utils.py .
COPY docling_converter.py .
COPY hierarchical_chunker.py .
COPY sales_manual_chunker.py .
COPY query_classifier.py .
COPY intent_extractor.py .
COPY watson_assistant_service.py .
COPY table_lookup_service.py .
COPY server_mtm_mapper.py .
COPY reranker_service.py .
COPY activation_feature_service.py .
COPY physical_feature_service.py .
COPY withdrawal_status.py .
COPY announcement_service.py .
COPY sources.json .
COPY ibm_docs_tree.py .
COPY chunk_tree.py .
COPY software_levels.py .
COPY manual_refresh.py .
COPY software_product_lookup.py .
COPY software_lifecycle_service.py .
COPY software_programs.json .
COPY software_manuals_index.json .
COPY software_licence_service.py .
COPY software_licences.json .
COPY answer_guard.py .
COPY usage_metrics.py .
COPY learning_service.py .
COPY power_performance_service.py .
COPY power_performance.json .
COPY power_performance_extra.json .
COPY answer_stream.py .
COPY rpq_service.py .


# Create PDF directory and copy sample PDFs
RUN mkdir -p /app/pdfs
COPY pdfs/*.pdf /app/pdfs/

# ============================================================================
# Production Stage
# ============================================================================
FROM python:3.12-slim

# Install only runtime dependencies (curl required for Podman healthcheck)
RUN sed -i 's#http://deb.debian.org#https://deb.debian.org#g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || true; \
    apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy installed packages from builder
COPY --from=builder /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Copy application
COPY --from=builder /app/app.py .
COPY --from=builder /app/web_scraper.py .
COPY --from=builder /app/docling_config.py .
COPY --from=builder /app/token_utils.py .
COPY --from=builder /app/docling_converter.py .
COPY --from=builder /app/hierarchical_chunker.py .
COPY --from=builder /app/sales_manual_chunker.py .
COPY --from=builder /app/query_classifier.py .
COPY --from=builder /app/intent_extractor.py .
COPY --from=builder /app/watson_assistant_service.py .
COPY --from=builder /app/table_lookup_service.py .
COPY --from=builder /app/server_mtm_mapper.py .
COPY --from=builder /app/reranker_service.py .
COPY --from=builder /app/activation_feature_service.py .
COPY --from=builder /app/physical_feature_service.py .
COPY --from=builder /app/withdrawal_status.py .
COPY --from=builder /app/announcement_service.py .
COPY --from=builder /app/sources.json .
COPY --from=builder /app/ibm_docs_tree.py .
COPY --from=builder /app/chunk_tree.py .
COPY --from=builder /app/software_levels.py .
COPY --from=builder /app/manual_refresh.py .
COPY --from=builder /app/software_product_lookup.py .
COPY --from=builder /app/software_lifecycle_service.py .
COPY --from=builder /app/software_programs.json .
COPY --from=builder /app/software_manuals_index.json .
COPY --from=builder /app/software_licence_service.py .
COPY --from=builder /app/software_licences.json .
COPY --from=builder /app/answer_guard.py .
COPY --from=builder /app/usage_metrics.py .
COPY --from=builder /app/learning_service.py .
COPY --from=builder /app/power_performance_service.py .
COPY --from=builder /app/power_performance.json .
COPY --from=builder /app/power_performance_extra.json .
COPY --from=builder /app/answer_stream.py .
COPY --from=builder /app/rpq_service.py .

COPY --from=builder /app/pdfs /app/pdfs

# Environment variables with defaults
ENV OPENSEARCH_HOST=opensearch-service \
    OPENSEARCH_PORT=9200 \
    OPENSEARCH_USERNAME=admin \
    OPENSEARCH_PASSWORD=admin \
    OPENSEARCH_DB_PREFIX=rag \
    OPENSEARCH_INDEX_NAME=default \
    OPENSEARCH_NUM_SHARDS=1 \
    LLAMA_HOST=llama-service \
    LLAMA_PORT=8080 \
    PDF_DIR=/app/pdfs \
    DOCLING_MODELS_PATH=/app/docling-models \
    USE_DOCLING=false \
    ENABLE_TABLES=true \
    ENABLE_OCR=false \
    DOCLING_CHUNK_SIZE=768 \
    DOCLING_CHUNK_OVERLAP=50 \
    PDF_CHUNK_SIZE=100 \
    CORS_ORIGIN=* \
    PYTHONUNBUFFERED=1

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD python -c "import requests; requests.get('http://localhost:8080/health', timeout=5)"

# Run with gunicorn for production
# Timeout set to 1800s (30 minutes) to allow for large Sales Manual chunking and embedding
# Using 1 worker to ensure consistent responses (no worker-level caching issues)
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "8", "--timeout", "1800", "--access-logfile", "-", "--error-logfile", "-", "app:app"]