FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY receptionist receptionist
COPY lab lab
RUN pip install --no-cache-dir . && useradd --create-home app && mkdir /data && chown app /data
USER app
ENV RECEPTIONIST_DB=/data/receptionist.db
VOLUME /data
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health', timeout=3)"
CMD ["uvicorn", "--factory", "receptionist.server:create_app", "--host", "0.0.0.0", "--port", "8000"]
