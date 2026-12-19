# Optional reranker service (see docker-compose.example.yml, profile "rerank").
# Default build is CPU-only torch (small); a GPU host builds with --build-arg TORCH_INDEX=https://download.pytorch.org/whl/cu124
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
ARG TORCH_INDEX=https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir torch --index-url ${TORCH_INDEX} \
    && pip install --no-cache-dir transformers
WORKDIR /app
COPY server.py .
ENV HF_HOME=/models
EXPOSE 8732
CMD ["python", "server.py"]
