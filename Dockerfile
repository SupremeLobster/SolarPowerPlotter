FROM python:3.14-alpine

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    DATA_FILE=/data/data.sqlite3 MPLCONFIGDIR=/tmp/matplotlib
WORKDIR /app

RUN apk upgrade --no-cache && apk add --no-cache tzdata && mkdir /data && chown 10001:10001 /data

COPY requirements.txt .
RUN python -m pip install --no-cache-dir --only-binary=:all: --require-hashes -r requirements.txt \
    && python -m pip check \
    && python -m pip uninstall -y pip

COPY SolarPowerPlotterWeb.py ./
COPY solarview/ solarview/
COPY static/ static/
COPY templates/ templates/

USER 10001:10001
EXPOSE 5000
CMD ["python", "SolarPowerPlotterWeb.py"]
