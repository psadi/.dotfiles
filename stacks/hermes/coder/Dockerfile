FROM nousresearch/hermes-agent:v1.0.5
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git openssh-client build-essential python3-venv \
    unzip xz-utils zstd gnupg gh && rm -rf /var/lib/apt/lists/*
# mise for per-session toolchains, installed system-wide for the hermes user
RUN curl -fsSL https://mise.run | sh \
    && cp /root/.local/bin/mise /usr/local/bin/mise \
    && chmod 755 /usr/local/bin/mise
# OpenCode CLI, copied out of root's home so the unprivileged hermes user can run it
RUN curl -fsSL https://opencode.ai/v2/install | bash \
    && cp /root/.opencode/bin/opencode /usr/local/bin/opencode \
    && chmod 755 /usr/local/bin/opencode
RUN opencode --version && mise --version && gh --version | head -1
RUN mkdir -p /workspace
WORKDIR /workspace
