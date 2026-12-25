FROM node:22-alpine

WORKDIR /app
COPY server-lan.mjs index.html ./

ENV NODE_ENV=production
ENV HOST=0.0.0.0
ENV PORT=8080
ENV MAX_CONNECTIONS=10000
ENV MAX_ROOMS=5000

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD wget -qO- http://127.0.0.1:8080/health || exit 1

CMD ["node", "server-lan.mjs"]
