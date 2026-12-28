FROM docker.io/library/node:24-bookworm

ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

RUN npm install --prefix /opt/eqa --ignore-scripts --no-audit --no-fund @playwright/test@1.66.1 \
    && /opt/eqa/node_modules/.bin/playwright install --with-deps chromium \
    && chmod -R a+rX /opt/eqa /ms-playwright

USER 1000:1000
