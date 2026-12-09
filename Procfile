release: flask --app server:create_app db upgrade
web: gunicorn --bind 0.0.0.0:$PORT "server:create_app()"