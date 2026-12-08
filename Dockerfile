FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

# 依赖全部为纯 Python 包或带预编译 wheel，无需编译器。
# 原先安装 build-essential 只是增大镜像体积与攻击面，这里移除。
COPY requirements.txt requirements.lock /app/
RUN pip install --no-cache-dir -r requirements.txt

# acrawler.js 需要 JS 引擎生成 __ac_signature：py_mini_racer 为主，node 为兜底。
# slim 镜像默认不带 node，这里补装；gosu 用于入口脚本以 root 修正挂载目录属主后降权运行。
RUN apt-get update \
    && apt-get install -y --no-install-recommends nodejs gosu \
    && rm -rf /var/lib/apt/lists/*

COPY . /app

# 创建非 root 运行时用户（appuser, UID 10001）。
# 注意：不再在构建期 chown /app，也不再直接用 USER 降权，
# 因为 /app/data 是宿主机挂载卷，其属主由宿主机决定。
# 权限修正与降权改由 docker-entrypoint.sh 在容器启动时（仍以 root）完成，详见该脚本。
RUN useradd --system --create-home --uid 10001 appuser \
    && mkdir -p /app/data

COPY docker-entrypoint.sh /app/docker-entrypoint.sh
RUN chmod +x /app/docker-entrypoint.sh

EXPOSE 8000

ENTRYPOINT ["/app/docker-entrypoint.sh"]
