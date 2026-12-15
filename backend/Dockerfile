# Backend API. Build from this folder:  docker build -t gem-backend backend
FROM python:3.12-slim
WORKDIR /app
# requirements.txt is generated from pyproject.toml (uv export --no-dev --no-emit-project), with hashes, no dev tools
COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
# the code imports as the "backend" package, so the folder is copied to /app/backend
COPY . ./backend
ENV PYTHONUNBUFFERED=1 BACKEND_HOST=0.0.0.0 DATA_DIR=/data
EXPOSE 8000
CMD ["python", "-m", "backend.app"]
