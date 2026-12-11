FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GREENESTATE_DATA_DIR=/app/data

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
COPY sql ./sql
RUN pip install --no-cache-dir .
COPY .env.example ./.env.example
EXPOSE 8501
CMD ["streamlit", "run", "src/greenestate/dashboard.py", "--server.address=0.0.0.0", "--server.port=8501"]
