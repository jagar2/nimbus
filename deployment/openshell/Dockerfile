FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/scratch
RUN python -m pip install --no-cache-dir \
    "mcp>=2.3,<3" "jsonschema>=4.20" "httpx>=0.27,<1" "httpx2>=2.17,<3"
WORKDIR /app
COPY src/nimbus/agent_app /app/nimbus/agent_app
RUN touch /app/nimbus/__init__.py && \
    mkdir /scratch /grounding /trust && \
    chown 1000:1000 /scratch
COPY llm.md /grounding/llm.md
USER 1000:1000
WORKDIR /scratch
ENV PYTHONPATH=/app
ENTRYPOINT ["python", "-m", "nimbus.agent_app"]
