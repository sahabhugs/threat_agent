FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml /app/
COPY threat_agent /app/threat_agent
COPY datasets /app/datasets
RUN pip install --no-cache-dir '.[full,acceptance]' && python -m pip check

EXPOSE 8090
CMD ["python", "-m", "threat_agent.api"]
