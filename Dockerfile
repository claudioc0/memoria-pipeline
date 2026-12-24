# Imagem enxuta da API + interface web. Versões travadas em uv.lock; sem build de terceiros (--no-build).
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-build --no-install-project --extra api --no-dev

FROM python:3.12-slim
RUN useradd --create-home --uid 10001 app
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY src ./src
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app/src PYTHONUNBUFFERED=1
# Execuções (estado, checkpoints, artefatos) ficam em volume: nada disso vai para a imagem.
VOLUME /data
RUN mkdir -p /data && chown app /data
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:' + __import__('os').environ.get('PORT', '8000') + '/healthz')"
# Fora do endereço local o servidor exige MEMORIA_API_TOKEN, salvo na demonstração pública (MEMORIA_DEMO=1). Modo padrão: demonstração (--stub, sem custo).
ENTRYPOINT ["python", "-m", "memoria_pipeline.cli", "--runs-dir", "/data/runs"]
CMD ["serve", "--host", "0.0.0.0", "--stub"]
