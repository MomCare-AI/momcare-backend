release: python manage.py migrate --noinput && python manage.py createcachetable
web: python manage.py collectstatic --noinput && gunicorn config.wsgi:application
