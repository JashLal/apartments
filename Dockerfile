FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8000 \
    MYSQL_HOST=mysql \
    MYSQL_PORT=3306 \
    MYSQL_DATABASE=apartments \
    MYSQL_USER=apartments

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY app.py auth.py craigslist.py email_service.py gmail.py geocode.py zillow.py /app/
COPY static /app/static
COPY scripts/reset_password.py scripts/geocode_zillow_neighborhoods.py /app/scripts/

RUN addgroup --system dashboard \
    && adduser --system --ingroup dashboard dashboard

USER dashboard
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=2)" || exit 1

CMD ["python", "/app/app.py"]
