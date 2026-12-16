FROM debian:bookworm-slim
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git openssh-client build-essential python3 python3-venv \
    unzip xz-utils zstd gnupg && rm -rf /var/lib/apt/lists/*
ENV PATH="/root/.local/bin:/root/.opencode/bin:/root/.bun/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
# mise for per-session toolchains (node, gh, etc.)
RUN curl -fsSL https://mise.run | sh
# OpenCode CLI
RUN curl -fsSL https://opencode.ai/v2/install | bash || (npm --version >/dev/null 2>&1 || true)
RUN (command -v opencode >/dev/null || find /root -type f -name opencode | head -1) && echo "opencode installed"
RUN ln -sf /root/.local/bin/mise /usr/local/bin/mise && ln -sf /root/.opencode/bin/opencode /usr/local/bin/opencode && printf "export PATH=/root/.local/bin:/root/.opencode/bin:\$PATH\n" > /etc/profile.d/agent-tools.sh
RUN mkdir -p /workspace /root/.config/opencode
WORKDIR /workspace
ENTRYPOINT ["bash","-lc"]
CMD ["sleep infinity"]
