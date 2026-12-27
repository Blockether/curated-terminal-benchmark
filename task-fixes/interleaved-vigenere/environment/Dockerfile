# CTB fix: the layers of the upstream environment image
# (interleaved-vigenere-environment-9d9fa0a5aba4b859), on its multi-arch base, so the image
# builds for the CPU of ctb.arch. The upstream image is amd64 only. The NumPy pin is the pin
# of the shared benchmark toolkit; the verifier image gets the same pin.
# The word list comes from Debian 12, so the data of the task stays the same.
FROM python:3.13.15-slim-bookworm@sha256:2325bb286ec344af3e5898cc224b5844e2707ac6e26b1632516fd3edc84a5e26 AS data
WORKDIR /app
RUN apt-get update && \
    apt-get install -y --reinstall ca-certificates && \
    apt-get install -y --no-install-recommends wamerican && \
    update-ca-certificates && \
    rm -rf /var/lib/apt/lists/*
COPY generate_english_stats.py /tmp/generate_english_stats.py
COPY generate_sample.py /tmp/generate_sample.py
RUN mkdir -p /app/data && \
    cp /usr/share/dict/american-english /app/data/words.txt && \
    python3 /tmp/generate_english_stats.py /app/data && \
    python3 /tmp/generate_sample.py /app/data && \
    rm /tmp/generate_english_stats.py /tmp/generate_sample.py

# The agent works on Debian 13 (glibc 2.41) with the same Python 3.13.15.
FROM python:3.13.15-slim-trixie
WORKDIR /app
RUN apt-get update && \
    apt-get install -y ca-certificates && \
    rm -rf /var/lib/apt/lists/*
COPY --from=data /usr/share/dict/ /usr/share/dict/
COPY --from=data /app/data/ /app/data/
RUN pip install --no-cache-dir numpy==2.4.4
