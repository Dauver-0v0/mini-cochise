FROM python:3.12-alpine

RUN adduser -D -u 10001 audit
WORKDIR /app
COPY app.py .
USER audit

EXPOSE 8000
CMD ["python", "app.py"]
