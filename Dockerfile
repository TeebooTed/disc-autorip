# disc-autorip for Linux servers and Home Assistant hosts (amd64 and arm64).
#
#   docker build -t disc-autorip .
#   docker run -d --name disc-autorip --device /dev/sr0 --device /dev/sg1 -p 8765:8765 \
#     -v disc-autorip-data:/data -v /path/to/library:/library -e MAKEMKV_KEY=... disc-autorip
#
# See docs/docker.md. MakeMKV is built from its own source and binary packages here; no MakeMKV key is in the
# image: you give yours (or the current beta key) as MAKEMKV_KEY.

ARG BASE=ubuntu:24.04

# ---------------------------------------------------------------- MakeMKV
FROM ${BASE} AS makemkv
# The two packages are versioned separately (a source-only fix can bump oss alone): see the "MakeMKV for Linux"
# forum post, https://forum.makemkv.com/forum/viewtopic.php?f=3&t=224, and add their checksums to makemkv.sha256.
ARG MAKEMKV_BIN=2.1.0
ARG MAKEMKV_OSS=2.1.1
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential pkg-config ca-certificates curl \
      libc6-dev libssl-dev libexpat1-dev libavcodec-dev zlib1g-dev \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY packaging/docker/makemkv.sha256 /build/
RUN set -eux; \
    for f in "makemkv-bin-${MAKEMKV_BIN}.tar.gz" "makemkv-oss-${MAKEMKV_OSS}.tar.gz"; do \
      curl -fsSLO "https://download.makemkv.com/download/$f"; \
      grep -E "^[0-9a-f]{64}  $f\$" makemkv.sha256 > "$f.sha256" || { echo "no checksum for $f in makemkv.sha256" >&2; exit 1; }; \
      sha256sum -c "$f.sha256"; tar xzf "$f"; \
    done
RUN set -eux; cd "makemkv-oss-${MAKEMKV_OSS}"; \
    ./configure --prefix=/usr --disable-gui; make -j"$(nproc)"; make install DESTDIR=/out; \
    install -D -m 644 License.txt /out/usr/share/doc/makemkv/License-oss.txt
# makemkv-bin's install asks you to accept MakeMKV's licence first (src/eula_en_linux.txt, kept in the image).
# It allows repackaging the Linux part like this, with the program files and licence unchanged.
RUN set -eux; cd "makemkv-bin-${MAKEMKV_BIN}"; mkdir -p tmp; echo accepted > tmp/eula_accepted; \
    make install DESTDIR=/out PREFIX=/usr; test -x /out/usr/bin/makemkvcon; \
    install -D -m 644 src/eula_en_linux.txt /out/usr/share/doc/makemkv/EULA.txt

# ---------------------------------------------------------------- the image
FROM ${BASE} AS runtime
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 ffmpeg mkvtoolnix gddrescue eject fuseiso tini faketime \
      ca-certificates tzdata libexpat1 zlib1g util-linux passwd \
 && (apt-get install -y --no-install-recommends libssl3t64 || apt-get install -y --no-install-recommends libssl3) \
 && rm -rf /var/lib/apt/lists/*
COPY --from=makemkv /out/ /
RUN ldconfig && command -v setpriv fuseiso ddrescue mkvmerge ffmpeg eject tini faketime makemkvcon >/dev/null

WORKDIR /app
COPY LICENSE autorip.py autorip_settings.py config.example.ini overrides.example.tsv /app/
COPY disc_autorip /app/disc_autorip
COPY ui /app/ui
COPY packaging/docker/autorip /usr/local/bin/autorip
COPY packaging/docker/entrypoint.sh /usr/local/bin/docker-entrypoint
RUN python3 -m compileall -q /app/disc_autorip /app/autorip.py /app/autorip_settings.py

ENV DISC_AUTORIP_CONTAINER=1 \
    DISC_AUTORIP_HOME=/data \
    DISC_AUTORIP_LAUNCHER=/usr/local/bin/autorip \
    DISC_AUTORIP_LIBRARY=/library \
    HOME=/data/home \
    PYTHONUNBUFFERED=1
VOLUME ["/data"]
EXPOSE 8765
HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --start-interval=5s \
  CMD ["sh", "-c", "kill -0 \"$(cat /data/state/serve.pid)\""]
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/docker-entrypoint"]
CMD ["--serve"]

# ---------------------------------------------------------------- tests (CI: docker build --target test .)
FROM runtime AS test
ARG DEBIAN_FRONTEND=noninteractive
# What the Mac-side and Home Assistant tests drive for real: curl, nc and a Mosquitto broker.
RUN apt-get update && apt-get install -y --no-install-recommends curl netcat-openbsd mosquitto \
 && rm -rf /var/lib/apt/lists/*
COPY tests /app/tests
COPY packaging/macos /app/packaging/macos
RUN DISC_AUTORIP_CONTAINER=0 python3 -m unittest discover -s /app/tests

FROM runtime
