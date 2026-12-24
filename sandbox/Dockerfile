# One container per agent. Add the toolchains your repositories need here.
FROM node:22-slim AS node

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ripgrep make && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && pip install --no-cache-dir uv==0.14.0 \
 && uv venv /opt/agent \
 && uv pip install --no-cache --python /opt/agent/bin/python claude-agent-sdk==0.2.205
COPY run_agent.py /opt/agent/run_agent.py
RUN useradd --uid 10001 --create-home agent && install -d -o agent -g agent /work
USER agent
WORKDIR /work
ENV CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
    CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1 \
    CLAUDE_CODE_MAX_OUTPUT_TOKENS=16000 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_BREAK_SYSTEM_PACKAGES=1 PATH=/home/agent/.local/bin:$PATH
