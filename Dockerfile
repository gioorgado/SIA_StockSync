FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

# Which app this container runs: portal, pos, inventory, supplier, or equipment
ENV APP=portal PORT=8000 PYTHONUNBUFFERED=1
CMD ["sh", "-c", "uvicorn ${APP}.app:app --host 0.0.0.0 --port ${PORT}"]
