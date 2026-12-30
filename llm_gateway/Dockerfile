FROM python:3.10-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py providers.py tracing.py ./

EXPOSE 8800
# A non-root user: this process holds the API key and faces the SDK.
RUN useradd -m gw && chown -R gw /app
USER gw

CMD ["python", "app.py"]
