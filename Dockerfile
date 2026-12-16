FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
# tcpdump is only used by the capture service (bind captures); the other services never run it.
# flite is the computer voice that turns a phone menu's typed words into audio (voice/ivr.py).
RUN apt-get update && apt-get install -y --no-install-recommends tcpdump flite && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN SECRET_KEY=build python manage.py collectstatic --noinput
CMD ["gunicorn", "switch.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3"]
