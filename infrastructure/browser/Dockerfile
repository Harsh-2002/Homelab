FROM ghcr.io/selkies-project/selkies/base:main-ubuntu26.04@sha256:766bbb79c4e13a9e44f0cae75c517d96ecd024eb9ed004894f1f69b2adf6ea0e

USER 0
SHELL ["/bin/sh", "-c"]
RUN selkies-privileged-files release

USER 1000
SHELL ["/usr/bin/fakeroot", "--", "/bin/sh", "-c"]
RUN apt-get update && apt-get install -y --no-install-recommends \
      openbox nodejs npm fonts-liberation fonts-noto-color-emoji \
    && curl -fsSL -o /tmp/chrome.deb \
      https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb \
    && apt-get install -y --no-install-recommends /tmp/chrome.deb \
    && rm /tmp/chrome.deb \
    && apt-get clean && rm -rf /var/lib/apt/lists/*
RUN npm install --global --prefix /home/ubuntu/.local @playwright/cli@0.1.23 \
    && npm cache clean --force

USER 0
SHELL ["/bin/sh", "-c"]
RUN selkies-privileged-files restore
COPY --chown=1000:1000 --chmod=755 services/openbox/run /etc/service/openbox/run
COPY --chown=1000:1000 --chmod=755 services/chrome/run /etc/service/chrome/run
ENV SHELL=/bin/bash USER=ubuntu HOME=/home/ubuntu
WORKDIR /home/ubuntu
USER 1000
ENTRYPOINT ["/etc/container-entrypoint.sh"]
