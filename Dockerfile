
# Two targets: "runtime" for the application, "test" adds test tools
# and the system dependencies required by the OSM pipeline tests.

FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN useradd --create-home app

COPY requirements.txt requirements-dev.txt ./

RUN pip install --no-cache-dir -r requirements.txt

COPY . .

USER app

CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000"]


# Test image only: OSM dependencies do not enter the production runtime.

FROM runtime AS test

USER root

RUN apt-get update \
    && apt-get install -y --no-install-recommends libexpat1 \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
    -r requirements-dev.txt \
    -r requirements-osm.txt

USER app

CMD ["pytest"]
