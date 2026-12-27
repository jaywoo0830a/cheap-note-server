FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    CHEAP_NOTE_DB=/data/library.sqlite3 CHEAP_NOTE_BIND=0.0.0.0
WORKDIR /app
RUN mkdir /data && chown 10001:10001 /data && chmod 700 /data
COPY server.py .
USER 10001:10001
EXPOSE 8765
HEALTHCHECK --interval=20s --timeout=5s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import http.client as h; c=h.HTTPConnection('127.0.0.1',8765,timeout=3); c.request('GET','/healthz'); exit(c.getresponse().status != 200)"]
ENTRYPOINT ["python", "/app/server.py"]
