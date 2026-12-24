# magpie 订阅网关镜像：把部署机上的静态二进制打包进容器。
# magpie 本体是静态编译 Go 二进制，不进 git 仓库（88MB），
# 部署前由运维放置在 deploy/docker/magpie/magpie（见 README）。
#
# 为什么需要 socat 转发：magpie 网关只监听 127.0.0.1:3425（设计如此，
# 无鉴权），容器外不可达。entrypoint 在容器 eth0 地址上起 socat 转发，
# 使 compose 网络内其它服务可以通过 http://magpie:3425 访问，
# 同时保持 magpie 进程本身不暴露在任何非回环接口上。
FROM debian:bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends socat ca-certificates curl iproute2 \
    && rm -rf /var/lib/apt/lists/*

COPY magpie /usr/local/bin/magpie
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/magpie /usr/local/bin/entrypoint.sh

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
