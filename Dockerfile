FROM python:3.12-slim

ARG VERSION=unversioned
LABEL org.opencontainers.image.version="${VERSION}"

ENV PYTHONUNBUFFERED=1

WORKDIR /workspace

COPY agent_e2e/ /app/agent_e2e/
COPY run.py /app/run.py
COPY LICENSE /app/LICENSE

ENTRYPOINT ["python3", "/app/run.py"]
