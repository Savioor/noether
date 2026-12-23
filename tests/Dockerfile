FROM python:3.12-slim-bookworm

# Linux x86_64 release assets and SHA256 digests from the public releases.
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git jq libgcc-s1 libstdc++6 ripgrep ncurses-term \
    && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL --retry 3 https://github.com/herdrdev/herdr/releases/download/v0.9.5/herdr-linux-x86_64 -o /usr/local/bin/herdr \
    && echo '14d9e8bc8b4a9e0118d77c32266f76d461f09b40342eb23752960bd89f59929d  /usr/local/bin/herdr' | sha256sum -c - \
    && chmod 755 /usr/local/bin/herdr \
    && curl -fsSL --retry 3 https://github.com/anomalyco/opencode/releases/download/v1.18.29/opencode-linux-x64-baseline.tar.gz -o /tmp/opencode.tgz \
    && echo '03a3f2f063e23477e3e4c3a738eb389f56c5a6ecf54d6a5a6d91caab557f042d  /tmp/opencode.tgz' | sha256sum -c - \
    && tar -xzf /tmp/opencode.tgz -C /usr/local/bin opencode \
    && rm /tmp/opencode.tgz \
    && herdr --version && opencode --version

RUN pip install --no-cache-dir scikit-learn==1.7.2
COPY pyproject.toml herdr-plugin.toml /opt/noether/
COPY src/noether/ /opt/noether/src/noether/
RUN pip install --no-cache-dir /opt/noether
COPY tests/fetch_mnist.py /opt/suite/fetch_mnist.py
RUN python /opt/suite/fetch_mnist.py /opt/mnist

ENV HOME=/home/researcher \
    SHELL=/bin/bash \
    TERM=xterm-256color \
    LANG=C.UTF-8 \
    MNIST_DATA_DIR=/opt/mnist \
    RESULTS_DIR=/results \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1 \
    PYTHONUNBUFFERED=1 \
    OPENCODE_DISABLE_AUTOUPDATE=true \
    OPENCODE_DISABLE_DEFAULT_PLUGINS=true \
    OPENCODE_DISABLE_LSP_DOWNLOAD=true
RUN useradd --create-home --uid 1000 --shell /bin/bash researcher \
    && mkdir /work /results \
    && chown researcher:researcher /work /results
COPY tests/check.py tests/prompt.md tests/run-herdr.sh /opt/suite/
COPY tests/opencode.json /etc/opencode/opencode.json
USER researcher
WORKDIR /work
RUN mkdir -p "$HOME/.config/herdr" "$HOME/.config/opencode" \
    && printf '[update]\nversion_check = false\nmanifest_check = false\n' > "$HOME/.config/herdr/config.toml" \
    && herdr integration install opencode \
    && opencode models > /dev/null

ENTRYPOINT ["bash", "/opt/suite/run-herdr.sh"]
CMD ["smoke"]
