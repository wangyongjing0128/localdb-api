# LocalDB API 生产部署 Runbook

适用于：**CentOS Stream 10 / x86_64**。所有生产环境均直接只读挂载仍在写入的 SQLite 数据库，并默认存在 MAC 绑定服务。

部署只保留以下文件，不传输源码、测试、文档或开发依赖：

```text
/opt/localdb-api/
├── compose.yaml
├── .env
└── deployment-config/
    └── config.yaml
```

数据库继续由原应用管理，Query API 使用 `network_mode: host` 和 Nginx `8080` 端口。

## 1. 检查环境

```bash
uname -m
cat /etc/centos-release
nginx -v
systemctl is-active firewalld
firewall-cmd --list-ports
ss -ltnp '( sport = :8080 )'
ip -o link show
```

检查实时数据库和写入进程：

```bash
ls -l /TaxControlService/tcs_tomcat/extend.db*
ps -ef | grep -E 'tomcat|java' | grep -v grep
```

确认：

- 输出 `x86_64`。
- `8080` 未被其他程序监听。
- `extend.db`、`extend.db-wal`、`extend.db-shm` 均存在。
- Tomcat 正在运行并写入数据库。

记录当前 MAC 绑定服务的状态，后续必须再次确认。

## 2. 安装 Docker 并防止 MAC 冲突

安装 Docker：

```bash
dnf -y install dnf-plugins-core
dnf config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo

dnf install -y \
  docker-ce \
  docker-ce-cli \
  containerd.io \
  docker-buildx-plugin \
  docker-compose-plugin
```

**首次启动 Docker 前**，创建配置，禁止生成 `docker0`：

```bash
cat > /etc/docker/daemon.json <<'EOF'
{
  "bridge": "none"
}
EOF
```

如果 `/etc/docker/daemon.json` 已存在，保留其他配置，仅合并 `"bridge": "none"`。

启动并验证：

```bash
systemctl enable --now docker
docker --version
docker compose version
docker info --format '{{.ServerVersion}}'
ip link show docker0 2>&1 || true
```

预期最后提示：

```text
Device "docker0" does not exist.
```

确认 MAC 绑定服务仍正常，再继续。

## 3. 准备最小部署文件

如果 `/opt/localdb-api` 已存在，先备份，不要直接覆盖。

```bash
mkdir -p /opt/localdb-api/deployment-config

curl -fsSL \
  https://raw.githubusercontent.com/wangyongjing0128/localdb-api/v0.1.1/compose.yaml \
  -o /opt/localdb-api/compose.yaml

curl -fsSL \
  https://raw.githubusercontent.com/wangyongjing0128/localdb-api/v0.1.1/config/example.yaml \
  -o /opt/localdb-api/deployment-config/config.yaml
```

拉取并校验镜像：

```bash
docker pull ghcr.io/wangyongjing0128/localdb-api:0.1.1

docker image inspect \
  --format '{{.Architecture}} {{index .Config.Labels "org.opencontainers.image.version"}} {{index .Config.Labels "org.opencontainers.image.revision"}}' \
  ghcr.io/wangyongjing0128/localdb-api:0.1.1
```

预期：

```text
amd64 0.1.1 <release commit SHA>
```

## 4. 直接挂载实时数据库

创建 `.env`，指定仍在写入的数据目录：

```bash
cat > /opt/localdb-api/.env <<'EOF'
LOCALDB_API_DATA_DIR=/TaxControlService/tcs_tomcat
EOF
```

不要复制、移动数据库，也不要修改 Tomcat 的目录和文件权限。

只设置 Query API 自己的配置权限：

```bash
chgrp -R 10001 /opt/localdb-api/deployment-config
chmod 2750 /opt/localdb-api/deployment-config
chmod 0640 /opt/localdb-api/deployment-config/config.yaml

# 大数据量生产环境默认查询超时设为 30 秒
sed -i 's/query_timeout_seconds: 2/query_timeout_seconds: 30/' \
  /opt/localdb-api/deployment-config/config.yaml

chgrp 10001 /opt/localdb-api/deployment-config/config.yaml
chmod 0640 /opt/localdb-api/deployment-config/config.yaml
```

检查 Compose 的实时挂载源：

```bash
cd /opt/localdb-api
docker compose config | grep -A 8 'volumes:'
```

确认 `/TaxControlService/tcs_tomcat` 被挂载到容器 `/data`。

`v0.1.1` 的示例 SQL 使用 CTE 和日期范围条件，以复用 `report_date` 索引。生产数据必须保持 `YYYY-MM-DD` 日期前缀。生产只读基准中，P95 从 25.718 秒降至 1.225 秒，业务结果保持一致。

执行只读验证：

```bash
docker run --rm \
  --user 10001:10001 \
  -v /TaxControlService/tcs_tomcat:/data:ro \
  --entrypoint python \
  ghcr.io/wangyongjing0128/localdb-api:0.1.1 \
  -c "import sqlite3; c=sqlite3.connect('file:/data/extend.db?mode=ro', uri=True); print(c.execute('PRAGMA schema_version').fetchone())"
```

预期返回类似 `(55,)` 的版本号元组。若提示无法打开数据库，先停止并检查挂载路径及 WAL/SHM 文件。

## 5. 启动 Query API

```bash
cd /opt/localdb-api
docker compose up -d
sleep 5
docker compose ps
```

验证本机：

```bash
curl --fail --silent --show-error http://127.0.0.1:8000/healthz

curl --fail --silent --show-error \
  http://127.0.0.1:8000/api/v1/queries/invoice-deletion-ratio
```

预期健康检查：

```json
{"status":"ok"}
```

查询值以实时数据库为准。失败时查看：

```bash
docker compose logs --tail=100 query-api
```

## 6. 配置 Nginx 和防火墙

如果 `/etc/nginx/conf.d/localdb-api.conf` 已存在，先备份。

创建独立配置，不修改现有 `80` 和 `443` 服务：

```bash
cat > /etc/nginx/conf.d/localdb-api.conf <<'EOF'
server {
    listen 8080;
    listen [::]:8080;

    server_name _;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
EOF
```

检查并加载：

```bash
nginx -t
systemctl reload nginx
```

放行 `8080`：

```bash
firewall-cmd --permanent --add-port=8080/tcp
firewall-cmd --reload
firewall-cmd --list-ports
```

验证本机反向代理：

```bash
curl --fail --silent --show-error http://127.0.0.1:8080/healthz
```

## 7. 最终验收

将 `<SERVER_IP>` 替换为实际公网 IP：

```bash
curl --connect-timeout 5 http://<SERVER_IP>:8080/healthz

curl --connect-timeout 5 \
  http://<SERVER_IP>:8080/api/v1/queries/invoice-deletion-ratio
```

同时确认：

- 公网返回 `status: ok` 和实际查询结果。
- MAC 绑定服务正常。
- `ip link show docker0` 提示不存在。
- `/opt/localdb-api` 中没有源码、测试或开发环境。

接口文档地址：

```text
http://<SERVER_IP>:8080/docs
```

## 8. 日常管理

```bash
cd /opt/localdb-api
```

```bash
# 状态和日志
docker compose ps
docker compose logs --tail=100 query-api

# 修改 YAML 后重启
docker compose restart query-api

# 停止与启动
docker compose down
docker compose up -d

# 检查 Nginx
nginx -t
systemctl reload nginx
```

`down` 不会删除 `/TaxControlService/tcs_tomcat` 中的数据库，不要在没有备份时修改或删除该目录。

## 9. 升级与回滚

1. 备份 YAML 和数据库。
2. 在 `compose.yaml` 中设置明确的新镜像版本，不使用 `latest`。
3. 执行：
   ```bash
   docker compose pull
   docker compose up -d
   ```
4. 重复第 7 步验收。
5. 失败时改回旧版本并再次执行 `docker compose up -d`。

## 10. 故障速查

| 现象 | 优先检查 |
| --- | --- |
| `unable to open database file` | 实际挂载源、数据库及 WAL/SHM 是否存在、容器是否可读 |
| 绑定 MAC 的服务异常 | `/etc/docker/daemon.json` 是否包含 `"bridge": "none"`，`docker0` 是否出现 |
| `IPv4 forwarding is disabled` | 主机网络模式不需要开启转发，不要修改内核设置 |
| 本机正常、公网超时 | Nginx 监听、firewalld、云安全组和公网 IP |
| 启动或查询失败 | `docker compose logs --tail=100 query-api` |
