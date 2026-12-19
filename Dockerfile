FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8000
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid app --no-create-home app && mkdir -p /app/media && chown -R app:app /app
USER app
RUN BUILD_STATIC_MANIFEST=1 python manage.py collectstatic --noinput \
    && test -s /app/staticfiles/staticfiles.json
EXPOSE 8000
CMD ["gunicorn","-c","gunicorn.conf.py","config.wsgi:application"]
