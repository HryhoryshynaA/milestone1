# One image for both roles. The command decides what runs:
#   python3 coordinator.py   or   python3 replica.py
FROM python:3.12-slim
WORKDIR /app
COPY app/ /app/
ENV PYTHONUNBUFFERED=1
CMD ["python3", "coordinator.py"]
