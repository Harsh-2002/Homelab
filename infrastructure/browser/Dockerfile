FROM ghcr.io/selkies-project/selkies/base:main-ubuntu26.04@sha256:766bbb79c4e13a9e44f0cae75c517d96ecd024eb9ed004894f1f69b2adf6ea0e

USER 0
SHELL ["/bin/sh", "-c"]
RUN selkies-privileged-files release

USER 1000
SHELL ["/usr/bin/fakeroot", "--", "/bin/sh", "-c"]
ARG BRAVE_VERSION=1.101.68
ARG BRAVE_KEYRING_VERSION=1.20
ARG BRAVE_DEB_SHA256=b42cd44a50005c4bae9779ce6376051336722da3de0672fb5260d9c472a0cb25
ARG BRAVE_KEYRING_DEB_SHA256=9ea8725ad4241e4d30bc31b0d5213c7ce24b1dcd5247875b2de1bcba8c4e9b00
RUN apt-get update \
    && apt-get install -y --no-install-recommends openbox nodejs npm fonts-liberation fonts-noto-color-emoji ca-certificates curl \
    && curl -fsSL -o /tmp/brave-browser.deb \
      "https://brave-browser-apt-release.s3.brave.com/pool/main/b/brave-browser/brave-browser_${BRAVE_VERSION}_amd64.deb" \
    && echo "${BRAVE_DEB_SHA256}  /tmp/brave-browser.deb" | sha256sum -c - \
    && curl -fsSL -o /tmp/brave-keyring.deb \
      "https://brave-browser-apt-release.s3.brave.com/pool/main/b/brave-keyring/brave-keyring_${BRAVE_KEYRING_VERSION}-1.deb" \
    && echo "${BRAVE_KEYRING_DEB_SHA256}  /tmp/brave-keyring.deb" | sha256sum -c - \
    && apt-get install -y --no-install-recommends /tmp/brave-keyring.deb /tmp/brave-browser.deb \
    && rm -f /tmp/brave-browser.deb /tmp/brave-keyring.deb \
    && apt-get clean && rm -rf /var/lib/apt/lists/*
RUN npm install --global --prefix /home/ubuntu/.local @playwright/cli@0.1.23 \
    && npm cache clean --force

USER 0
SHELL ["/bin/sh", "-c"]
RUN selkies-privileged-files restore
COPY --chown=1000:1000 --chmod=755 services/openbox/run /etc/service/openbox/run
COPY --chown=1000:1000 --chmod=755 services/brave/run /etc/service/brave/run
ENV SHELL=/bin/bash USER=ubuntu HOME=/home/ubuntu
WORKDIR /home/ubuntu
USER 1000
ENTRYPOINT ["/etc/container-entrypoint.sh"]
