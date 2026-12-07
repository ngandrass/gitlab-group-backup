FROM python:3.15-alpine

# Install runtime dependencies
RUN set -ex && \
    apk add --no-cache curl

# Add dependency management files
COPY ./poetry.lock /app/
COPY ./pyproject.toml /app/
WORKDIR /app

# Install Poetry and Python packages
ENV POETRY_VERSION=2.5.1
RUN set -ex && \
    curl -sSL https://install.python-poetry.org | python - --version=${POETRY_VERSION} && \
    export PATH="/root/.local/bin:${PATH}" && \
    poetry config virtualenvs.create false && \
    # Install dependencies using poetry
    poetry install --no-root && \
    # Create output directory
    mkdir -p /data

# Add application code
COPY . /app

# Run application
CMD ["/bin/sh", "-c", "/app/main.py --gitlab-url=${GITLAB_URL} --access-token=${GITLAB_ACCESS_TOKEN} --group-id=${GITLAB_GROUP_ID} --output-dir=/data ${ADDITIONAL_ARGS}"]
