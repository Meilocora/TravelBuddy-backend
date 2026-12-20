release: flask --app server:create_app db upgrade
web: gunicorn --bind 0.0.0.0:$PORT --threads 4 "server:create_app()"