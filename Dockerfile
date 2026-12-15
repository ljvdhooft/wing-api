# wing CLI and emulator. Default: an emulator on 2222 (TCP + UDP discovery/meters) and 2223 (OSC).
#   docker run --rm -p 2222:2222/tcp -p 2222:2222/udp -p 2223:2223/udp wingapi
#   docker run --rm -it wingapi cmd --host 10.0.0.129
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY wingapi ./wingapi
RUN pip install ".[cli]" && rm -rf /src

RUN useradd --create-home --uid 10001 wing
USER wing
WORKDIR /home/wing

EXPOSE 2222/tcp 2222/udp 2223/udp
ENTRYPOINT ["wing"]
CMD ["emulate"]
