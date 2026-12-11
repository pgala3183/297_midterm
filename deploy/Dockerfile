FROM python:3.12-slim

WORKDIR /app
COPY harness ./harness
COPY harness.toml pyproject.toml README.md ./

# For brain = "claude-sdk":
# RUN pip install --no-cache-dir claude-agent-sdk
# For brain = "claude-cli" (needs Node.js):
# RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm \
#     && npm install -g @anthropic-ai/claude-code && rm -rf /var/lib/apt/lists/*

ENV HARNESS_HOME=/app PYTHONUNBUFFERED=1
VOLUME ["/app/data", "/app/workspace"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/state', timeout=3)"

CMD ["python", "-m", "harness", "run", "--no-console", "--host", "0.0.0.0"]
