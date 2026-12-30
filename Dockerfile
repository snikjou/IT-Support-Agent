# Web app image. The base image is pinned by digest, and Dependabot updates it.
FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv

COPY requirements.txt .
RUN pip install -r requirements.txt
COPY src/app ./app

USER 65534:65534
EXPOSE 8000
# No access log: it records query strings, which will carry sign-in codes.
CMD ["uvicorn", "--factory", "app.main:app_from_environment", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
