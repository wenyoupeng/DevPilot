# DevPilot 一体化运行时镜像：web 服务 / ai-worker / rd-worker / skills-sync 共用。
# 依赖版本与生产冻结清单逐一对齐（deploy/docker/requirements.txt）。
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# 运行时系统依赖：git（知识库同步/rd 工作区）、openssh-client（gitee 拉推）、
# socat（备用端口转发）、curl（健康检查）。
RUN apt-get update && apt-get install -y --no-install-recommends \
    git openssh-client socat ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

# 安装 docker CLI（仅客户端；rd-worker 通过挂载的宿主 socket 起隔离容器）
RUN install -m 0755 -d /etc/apt/keyrings \
    && curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc \
    && chmod a+r /etc/apt/keyrings/docker.asc \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian bookworm stable" > /etc/apt/sources.list.d/docker.list \
    && apt-get update && apt-get install -y --no-install-recommends docker-ce-cli \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/devpilot

# 先装冻结依赖，再以 --no-deps 安装包本体：保证版本逐一对齐生产
COPY deploy/docker/requirements.txt /opt/devpilot/requirements.txt
RUN pip install -r /opt/devpilot/requirements.txt

COPY pyproject.toml README.md /opt/devpilot/
COPY src/ /opt/devpilot/src/
RUN pip install --no-deps .

# 数据目录（挂载卷）：状态库/向量/知识库镜像/收件箱/rd 数据
RUN mkdir -p /var/lib/kb-mcp /var/lib/kb-mcp-library /var/lib/kb-mcp-inbox /var/lib/kb-rd

COPY deploy/docker/entrypoint-web.sh deploy/docker/entrypoint-ai-worker.sh \
     deploy/docker/entrypoint-rd-worker.sh deploy/docker/entrypoint-skills-sync.sh \
     /opt/devpilot/bin/
RUN chmod +x /opt/devpilot/bin/*.sh

EXPOSE 18765
CMD ["/opt/devpilot/bin/entrypoint-web.sh"]
