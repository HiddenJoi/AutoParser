FROM python:3.13-slim AS remote

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt requirements-neural.txt /app/
ARG LOCAL_SEARCH=0
ARG INSTALL_NEURAL=0
RUN pip install --no-cache-dir -r requirements.txt \
    && if [ "$LOCAL_SEARCH" = "1" ] || [ "$INSTALL_NEURAL" = "1" ]; then \
         apt-get update && apt-get install -y --no-install-recommends libgomp1 libstdc++6 \
         && pip install --no-cache-dir -r requirements-neural.txt \
         && python -c "import numpy, onnxruntime, tokenizers"; \
       fi \
    && useradd --uid 10001 --no-create-home parser \
    && mkdir /data \
    && chown parser:parser /data
COPY autoparser /app/autoparser
COPY miniapp/public /app/miniapp/public
USER parser
CMD ["python", "-m", "autoparser", "serve"]

# The remote stage can be built even after the standalone API moves to its own repository.
FROM remote AS embedded
USER root
COPY hse-api/pyproject.toml hse-api/README.md /app/hse-api/
COPY hse-api/hse_api/*.py /app/hse-api/hse_api/
RUN pip install --no-cache-dir --no-deps ./hse-api
USER parser
