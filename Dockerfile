# syntax=docker/dockerfile:1

# Phải khai báo trước FROM đầu tiên để dùng được trong `FROM ${APP_IMAGE}` bên dưới.
ARG APP_IMAGE=app

# ---- app: image CI xuất bản. KHÔNG chứa vnstock / vnstock-oapi (giấy phép riêng). ----
FROM python:3.10-slim-bookworm AS app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    CHARTS_DIR=/data/charts \
    HOME=/home/vnstock \
    VNSTOCK_OAPI_SESSION_BACKEND=file \
    VNSTOCK_OAPI_STATE_DIR=/var/lib/vnstock-oapi
# vnstock-oapi lưu phiên đăng nhập SSI dùng chung giữa các tiến trình; container không có keyring nên dùng file.
# fonts-dejavu-core: resvg cần font có dấu tiếng Việt để vẽ biểu đồ PNG; image slim không có font nào,
# thiếu font thì chữ trong ảnh biến mất mà không báo lỗi.
RUN apt-get update \
 && apt-get install -y --no-install-recommends fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10001 vnstock \
 && useradd --system --uid 10001 --gid vnstock --create-home --home-dir /home/vnstock --shell /usr/sbin/nologin vnstock \
 && install -d -o vnstock -g vnstock -m 700 /var/lib/vnstock-oapi
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY src ./src
RUN mkdir -p /data/charts && chown vnstock:vnstock /data/charts
USER vnstock
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"]
ENTRYPOINT ["python", "-m", "vnstock_mcp"]
CMD ["serve"]

# ---- runtime: máy triển khai tự build; cài dependency Vnstock từ kho chính thức. ----
# Mặc định dùng stage `app` ở trên. Để dùng image đã xuất bản:
#   docker build --target runtime --build-arg APP_IMAGE=docker.io/<user>/vnstock-mcp:latest .
FROM ${APP_IMAGE} AS runtime
USER root
COPY requirements-vnstock.txt /tmp/requirements-vnstock.txt
RUN pip install --no-cache-dir --require-hashes \
      --find-links https://vnstocks.com/api/packages/vnstock \
      --find-links https://vnstocks.com/api/packages/vnstock-oapi \
      -r /tmp/requirements-vnstock.txt \
 && rm /tmp/requirements-vnstock.txt
USER vnstock
