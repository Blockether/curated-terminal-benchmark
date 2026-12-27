# CTB fix: the layers of the upstream verifier image
# (interleaved-vigenere-verifier-16783c64c1923947), on its multi-arch base, so the image
# builds for the CPU of ctb.arch. The upstream image is amd64 only. The NumPy pin is the pin
# of the agent environment. test.sh also restores /app/data from tests/data.
FROM python:3.13.15-slim-trixie
RUN pip install --no-cache-dir pytest==9.1.1 pytest-json-ctrf==0.5.2
COPY . /tests/
RUN mkdir -p /app
RUN pip install --no-cache-dir numpy==2.4.4
