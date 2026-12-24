# magpie 网关容器化部署

magpie 是订阅网关：把 Devin/Codex 等订阅统一代理成 OpenAI/Anthropic 兼容 API，
DevPilot 的默认 provider（`devin/swe-2` 等模型）经它出网。

## 为什么不进 git

- `magpie` 二进制 88MB，属于部署制品，不是源码
- `home/` 数据目录含订阅凭据（logins.json、.codex/auth.json），**绝不能入库**

## 部署步骤（每台服务器一次性）

```bash
# 1. 放置二进制（从已部署机器复制，或重新安装）
cp magpie deploy/docker/magpie/magpie

# 2. 准备数据目录（从旧机器整体迁移）
sudo mkdir -p /opt/magpie/home
sudo tar xzf config.tgz -C /opt/magpie/home   # 得到 .config/magpie
sudo tar xzf codex.tgz  -C /opt/magpie/home   # 得到 .codex
sudo tar xzf cache.tgz  -C /opt/magpie/home   # 得到 .cache/magpie（bun 运行时+插件）

# 3. 随 compose 构建启动
docker compose --env-file devpilot.env up -d --build magpie
```

## 拓扑

```
app/ai-worker --(httpx 直连,无代理)--> http://magpie:3425
                                            |
                                     magpie 上游调用(订阅厂商 API,境外)
                                            经 HTTP_PROXY=http://squid:3128
                                            → squid → proxy-bridge → sing-box → VPS
```

关键点：

- **消费方零代理**：app 容器内 httpx `trust_env=False`，直连 compose 内网 DNS 名
- **上游走代理**：magpie 容器注入 `HTTP_PROXY=squid:3128`，境外订阅 API 经既有的
  单点上联链出网，与 rd 隔离容器同一出口策略
- **3425 端口同时发布到宿主 127.0.0.1**：宿主机上的其它服务（或另一 compose 项目）
  也可以用 `http://127.0.0.1:3425`，但不暴露给局域网
