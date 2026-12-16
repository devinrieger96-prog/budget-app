FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/config PORT=8100 PUID=99 PGID=100 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore
# tzdata so "this month" and bills due today follow Unraid's time zone (TZ).
# Tesseract reads receipt photos (Add a transaction > Scan a receipt), the same as Pantry's recipe photos.
# More languages: add tesseract-ocr-fra, -deu, -spa... here and set OCR_LANG=eng+fra.
RUN apt-get update && apt-get install -y --no-install-recommends tzdata tesseract-ocr tesseract-ocr-eng tesseract-ocr-osd \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN chmod +x /app/entrypoint.sh
VOLUME /config
EXPOSE 8100
HEALTHCHECK CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8100/healthz')" || exit 1
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["sh", "-c", "gunicorn -w 1 --threads 16 --timeout 180 -b 0.0.0.0:${PORT} app:app"]
