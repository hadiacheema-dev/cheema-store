# The public demo website. It holds made-up sample records only.
FROM node:24-slim AS screens
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build -- --mode windows

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY backend/requirements.txt backend/requirements-windows.txt backend/
RUN pip install --no-cache-dir -r backend/requirements.txt -r backend/requirements-windows.txt
COPY backend/*.py backend/
COPY windows/production.py windows/
COPY demo/ demo/
COPY --from=screens /app/frontend/dist frontend/dist
RUN useradd --create-home demo
USER demo
ENV DEMO_PUBLIC=1 PORT=10000
EXPOSE 10000
CMD ["python", "demo/online.py"]
