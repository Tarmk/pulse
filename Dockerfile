FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY pulse ./pulse
RUN pip install --no-cache-dir . \
 && useradd --system --uid 10001 pulse \
 && mkdir /data && chown pulse /data

USER pulse
ENV PULSE_DB=/data/pulse.db \
    PULSE_HOST=0.0.0.0 \
    PULSE_PORT=8080
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/v1/health', timeout=3)"
CMD ["pulse", "serve"]
