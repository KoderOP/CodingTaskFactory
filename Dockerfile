# Runs the task factory itself inside a container. The pipeline starts its own
# containers (for tests and for Harbor), so it needs your machine's Docker:
#
#   docker build -t tracii-task-factory .
#   docker run --rm -v /var/run/docker.sock:/var/run/docker.sock \
#     -v "$PWD":"$PWD" -w "$PWD" tracii-task-factory tf validate --all
#
# Mount the repo at the same path as on your machine: the containers the
# pipeline starts are created by your machine's Docker, which only knows
# your machine's paths.
FROM python:3.12.12-slim-bookworm

COPY --from=docker:27-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker:27-cli /usr/local/libexec/docker/cli-plugins /usr/local/libexec/docker/cli-plugins

RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates make \
 && rm -rf /var/lib/apt/lists/* \
 && git config --system --add safe.directory '*'

WORKDIR /opt/taskfactory
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[harbor]"

ENV TF_HARBOR=harbor
CMD ["tf", "--help"]
