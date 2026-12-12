web: python manage.py migrate --noinput && python manage.py ensure_superuser && gunicorn facturacion_sri.wsgi --workers 2 --threads 4 --timeout 60 --log-file -
