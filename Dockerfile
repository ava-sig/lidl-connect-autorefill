FROM python:3.13-alpine

LABEL org.opencontainers.image.url="https://lidl-connect-autorefill.de" \
      org.opencontainers.image.source="https://github.com/ava-sig/lidl-connect-autorefill"

RUN addgroup -S app && adduser -S -G app app
WORKDIR /app

COPY app.py .
USER app

ENTRYPOINT ["python", "/app/app.py"]
