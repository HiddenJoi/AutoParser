FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt /app/
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --uid 10001 --no-create-home parser \
    && mkdir /data \
    && chown parser:parser /data
COPY autoparser /app/autoparser
COPY miniapp/public /app/miniapp/public
USER parser
CMD ["python", "-m", "autoparser", "serve"]
