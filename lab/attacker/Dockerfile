FROM alpine:3.20

RUN apk add --no-cache \
    bash \
    bind-tools \
    ca-certificates \
    curl \
    ffuf \
    git \
    iproute2 \
    jq \
    nmap \
    nodejs \
    npm \
    openssh-client-default \
    proxychains-ng \
    py3-pip \
    python3 \
    socat \
    sshpass \
    && pip install --no-cache-dir --break-system-packages sqlmap

WORKDIR /workspace

CMD ["sh", "-c", "trap 'exit 0' TERM INT; while true; do sleep 3600 & wait $!; done"]
