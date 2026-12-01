# Container for running the task factory itself. Harbor and the build stage
# drive the host's Docker daemon through the mounted socket:
#
#   docker build -t tracii-task-factory .
#   docker run --rm -v /var/run/docker.sock:/var/run/docker.sock \
#     -v "$PWD":"$PWD" -w "$PWD" tracii-task-factory tf validate --all
#
# The repository is mounted at the same absolute path as on the host so that
# bind mounts created by the pipeline (docker run -v <worktree>:/app) resolve
# on the host daemon.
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
