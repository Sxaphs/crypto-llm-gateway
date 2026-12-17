FROM python:3.12-slim
RUN python -m venv /opt/bootstrap && /opt/bootstrap/bin/pip install --no-cache-dir uv==0.13.13 && ln -s /opt/bootstrap/bin/uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv PATH=/opt/venv/bin:$PATH \
    TIKTOKEN_CACHE_DIR=/opt/tiktoken-cache PYTHONUNBUFFERED=1
WORKDIR /supply
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-cache && \
    python -c "import tiktoken; assert tiktoken.get_encoding('cl100k_base').encode('ready')"
COPY . .
CMD ["python", "-m", "controller.service"]
