FROM python:3.13-alpine

WORKDIR /app
COPY ecs-deploy/ws_server.py index.html ./

ENV HOST=0.0.0.0
ENV PORT=8080
ENV DB_PATH=/tmp/nebula.db
ENV SERVE_STATIC_DIR=/app
ENV MAX_CONNECTIONS=4000
ENV MAX_ROOMS=2000

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD wget -qO- http://127.0.0.1:8080/health || exit 1

CMD ["python3", "-u", "/app/ws_server.py"]
