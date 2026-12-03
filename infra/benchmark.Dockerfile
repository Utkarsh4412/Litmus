ARG BASE_IMAGE=litmus-backend-dev:ci
FROM ${BASE_IMAGE}
RUN apt-get update && apt-get install -y --no-install-recommends git
COPY tools/benchmark-requirements.txt /tmp/benchmark-requirements.txt
RUN pip install --no-cache-dir -r /tmp/benchmark-requirements.txt
ENV GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0=/bench \
    GIT_CONFIG_KEY_1=core.filemode GIT_CONFIG_VALUE_1=false
WORKDIR /bench
