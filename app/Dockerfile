ARG TAILSCALE_VERSION=v1.102.5
ARG LIBOQS_VERSION=0.16.0
ARG LIBOQS_SHA256=162d5b510518ee5f285f82fa1f16402a885176e818bf1b1a4c3c91c9a2f01eae
ARG S6_OVERLAY_VERSION=3.2.3.2
ARG S6_OVERLAY_NOARCH_SHA256=5379750ed30a84bbd2e2dd74847ba6b5bd29cd0b2e3ea2ec58049b57eb2eda12
ARG S6_OVERLAY_X86_64_SHA256=e6befcc96a437a3831386ecfc51808c5d3e939dc5fe3c02ae9284599e8aa2408

FROM tailscale/tailscale:${TAILSCALE_VERSION} AS tailscale

# liboqs with ML-KEM only (Debian has no package): asyncssh finds it at import and offers
# post-quantum key exchange to the workers.
FROM python:3.14-slim AS liboqs
ARG LIBOQS_VERSION
ARG LIBOQS_SHA256
RUN apt-get update && apt-get install -y --no-install-recommends cmake gcc libc6-dev make \
  && rm -rf /var/lib/apt/lists/*
ADD --checksum=sha256:${LIBOQS_SHA256} \
  https://github.com/open-quantum-safe/liboqs/archive/refs/tags/${LIBOQS_VERSION}.tar.gz /tmp/liboqs.tar.gz
RUN tar -xzf /tmp/liboqs.tar.gz -C /tmp \
  && cmake -S /tmp/liboqs-${LIBOQS_VERSION} -B /tmp/build -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=ON \
    -DOQS_BUILD_ONLY_LIB=ON -DOQS_USE_OPENSSL=OFF -DOQS_MINIMAL_BUILD="KEM_ml_kem_768;KEM_ml_kem_1024" \
    -DCMAKE_INSTALL_PREFIX=/opt/liboqs -DCMAKE_INSTALL_LIBDIR=lib \
  && cmake --build /tmp/build -j"$(nproc)" \
  && cmake --install /tmp/build \
  && rm -rf /opt/liboqs/lib/cmake /opt/liboqs/lib/pkgconfig

# s6-overlay, which starts tailscaled and the manager in order and stops them in reverse.
FROM python:3.14-slim AS s6
ARG S6_OVERLAY_VERSION
ARG S6_OVERLAY_NOARCH_SHA256
ARG S6_OVERLAY_X86_64_SHA256
RUN apt-get update && apt-get install -y --no-install-recommends xz-utils && rm -rf /var/lib/apt/lists/*
ADD --checksum=sha256:${S6_OVERLAY_NOARCH_SHA256} \
  https://github.com/just-containers/s6-overlay/releases/download/v${S6_OVERLAY_VERSION}/s6-overlay-noarch.tar.xz /tmp/noarch.tar.xz
ADD --checksum=sha256:${S6_OVERLAY_X86_64_SHA256} \
  https://github.com/just-containers/s6-overlay/releases/download/v${S6_OVERLAY_VERSION}/s6-overlay-x86_64.tar.xz /tmp/x86_64.tar.xz
RUN mkdir /opt/s6 && tar -C /opt/s6 -Jxpf /tmp/noarch.tar.xz && tar -C /opt/s6 -Jxpf /tmp/x86_64.tar.xz

FROM python:3.14-slim

ARG ENV=production

# Development only: gdb, which `memray attach` needs to inject into a live process. The
# profilers themselves (py-spy, memray) are in requirements-dev.txt; see docs/profiling.md.
RUN apt-get update && apt-get -y upgrade && \
    if [ "$ENV" = "development" ]; then apt-get install -y --no-install-recommends gdb; fi && \
    rm -rf /var/lib/apt/lists/*

COPY --from=tailscale /usr/local/bin/tailscale /usr/local/bin/tailscaled /usr/local/bin/
COPY --from=liboqs /opt/liboqs/lib/ /usr/local/lib/
COPY --from=s6 /opt/s6/ /
RUN ldconfig

WORKDIR /app

COPY ./requirements.txt /app/requirements.txt
COPY ./requirements-test.txt /app/requirements-test.txt
COPY ./requirements-dev.txt /app/requirements-dev.txt

RUN pip install --no-cache-dir --upgrade pip setuptools wheel && \
    pip install --no-cache-dir --upgrade -r /app/requirements.txt && \
    if [ "$ENV" = "development" ]; then pip install --no-cache-dir --upgrade -r /app/requirements-dev.txt; fi

RUN python -c "from asyncssh.crypto import mlkem_available; assert mlkem_available, 'liboqs not loaded'"

COPY . /app
COPY s6/ /etc/s6-overlay/

ENV PYTHONUNBUFFERED=1
ENV MALLOC_ARENA_MAX=2

# A stop signal goes to the manager alone, and tailscaled stops once it has ended. A failed start stops the container,
# and the manager sees the container's environment.
ENV S6_CMD_RECEIVE_SIGNALS=1 S6_BEHAVIOUR_IF_STAGE2_FAILS=2 S6_KEEP_ENV=1 S6_KILL_GRACETIME=500 S6_VERBOSITY=1

# The health probe, the one port served on the container's own network.
EXPOSE 8080

# It has to be process 1.
ENTRYPOINT ["/init"]
CMD ["python", "main.py"]