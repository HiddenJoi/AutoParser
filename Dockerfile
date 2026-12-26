FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
ARG INSTALL_NEURAL=0
COPY requirements.txt requirements-neural.txt /app/
RUN pip install --no-cache-dir -r requirements.txt \
    && if [ "$INSTALL_NEURAL" = "1" ]; then \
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
