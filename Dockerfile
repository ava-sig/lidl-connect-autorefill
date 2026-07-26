FROM python:3.13-alpine

RUN addgroup -S app && adduser -S -G app app
WORKDIR /app

COPY app.py .
USER app

ENTRYPOINT ["python", "/app/app.py"]
