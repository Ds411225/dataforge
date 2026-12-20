FROM python:3.12-slim AS base
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/* \
 && useradd -r -u 10001 dataforge
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY dataforge ./dataforge
COPY dataops ./dataops
COPY ansible ./ansible
COPY infra ./infra
USER dataforge
EXPOSE 8080
HEALTHCHECK CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/healthz')"
CMD ["uvicorn", "dataforge.main:app", "--host", "0.0.0.0", "--port", "8080"]
