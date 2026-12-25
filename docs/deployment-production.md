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

入口选择：

- **新环境首次部署**：从第 1 步顺序执行。
- **已有环境升级**：直接执行第 9 步的版本检查和升级流程。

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

## 9. 已有环境升级与回滚

### 9.1 检查当前版本

```bash
docker inspect -f 'version: {{index .Config.Labels "org.opencontainers.image.version"}}' localdb-api-query-api-1

docker inspect -f 'revision: {{index .Config.Labels "org.opencontainers.image.revision"}}' localdb-api-query-api-1

grep -nE 'WITH totals|substr\(report_date|query_timeout_seconds' \
  /opt/localdb-api/deployment-config/config.yaml
```

判断：

- 镜像为 `0.1.0`，或 SQL 含 `substr(report_date`：需要升级。
- 镜像为 `0.1.1`、SQL 含 `WITH totals`、超时为 `30`：无需升级。
- 其他版本：先确认目标版本，不要直接覆盖配置。

### 9.2 备份并升级到 v0.1.1

```bash
cd /opt/localdb-api

cp compose.yaml compose.yaml.backup.$(date +%Y%m%d%H%M%S)
cp deployment-config/config.yaml \
  deployment-config/config.yaml.backup.$(date +%Y%m%d%H%M%S)
```

备份数据库必须使用 SQLite 一致的备份方式，不要在 Tomcat 写入时直接复制数据库文件。

下载 Candidate A 配置并恢复生产超时：

```bash
curl -fsSL \
  https://raw.githubusercontent.com/wangyongjing0128/localdb-api/v0.1.1/config/example.yaml \
  -o /opt/localdb-api/deployment-config/config.yaml

sed -i 's/query_timeout_seconds: 2/query_timeout_seconds: 30/' \
  /opt/localdb-api/deployment-config/config.yaml

chgrp 10001 /opt/localdb-api/deployment-config/config.yaml
chmod 0640 /opt/localdb-api/deployment-config/config.yaml
```

更新镜像并启动：

```bash
sed -i 's/localdb-api:0.1.0/localdb-api:0.1.1/' compose.yaml
docker compose pull
docker compose up -d
sleep 5
```

升级不重启 Tomcat、不修改数据库。按第 2 步确认 `"bridge": "none"` 仍然生效。

### 9.3 验证升级

```bash
docker inspect -f 'version: {{index .Config.Labels "org.opencontainers.image.version"}}' localdb-api-query-api-1

grep -n 'WITH totals' /opt/localdb-api/deployment-config/config.yaml

curl --fail --silent --show-error http://127.0.0.1:8080/healthz

curl --fail --silent --show-error \
  http://127.0.0.1:8000/api/v1/queries/invoice-deletion-ratio

ip link show docker0 2>&1 || true
```

预期：

- `version: 0.1.1`
- SQL 包含 `WITH totals`
- 健康检查和实际查询成功
- `docker0` 不存在
- MAC 绑定服务正常

最后执行第 7 步公网验收。

### 9.4 回滚

恢复刚才的 `compose.yaml` 和 `config.yaml` 备份，然后执行：

```bash
docker compose up -d
docker compose ps
```

再次检查绑定服务和 Query API。回滚不需要重启 Tomcat。

## 10. 故障速查

| 现象 | 优先检查 |
| --- | --- |
| `unable to open database file` | 实际挂载源、数据库及 WAL/SHM 是否存在、容器是否可读 |
| 绑定 MAC 的服务异常 | `/etc/docker/daemon.json` 是否包含 `"bridge": "none"`，`docker0` 是否出现 |
| `IPv4 forwarding is disabled` | 主机网络模式不需要开启转发，不要修改内核设置 |
| 本机正常、公网超时 | Nginx 监听、firewalld、云安全组和公网 IP |
| 启动或查询失败 | `docker compose logs --tail=100 query-api` |

## 11. 卸载部署实例

卸载只移除 Query API，不影响原应用、数据库或开发仓库。

### 11.1 停止并移除容器

```bash
cd /opt/localdb-api
docker compose down
docker ps -a
```

### 11.2 清理 Nginx

CentOS：

```bash
rm -f /etc/nginx/conf.d/localdb-api.conf
nginx -t
systemctl reload nginx
```

Ubuntu 同时删除 `sites-available/localdb-api` 和 `sites-enabled/localdb-api`；如果部署时替换过默认站点，先恢复对应备份，再执行 `nginx -t` 和 reload。

### 11.3 删除部署目录和可选镜像

确认开发仓库不在 `/opt/localdb-api` 后，执行：

```bash
rm -rf /opt/localdb-api
```

如不再需要镜像，可删除：

```bash
docker image rm \
  ghcr.io/wangyongjing0128/localdb-api:0.1.0 \
  ghcr.io/wangyongjing0128/localdb-api:0.1.1
```

Docker Engine 和 `/etc/docker/daemon.json` 可以保留，后续开发和重新部署仍会使用。**不要删除 `/root/workspace/localdb-api` 开发仓库、`/TaxControlService/tcs_tomcat` 实时数据库、GitHub Release 或其他环境。**

### 11.4 清理防火墙和公网入口

CentOS 如不再需要 Query API 公网入口：

```bash
firewall-cmd --permanent --remove-port=8080/tcp
firewall-cmd --reload
firewall-cmd --list-ports
```

在云安全组中只删除为该实例添加的 TCP 8080 入方向规则，保留其他来源和其他端口规则。如果其他服务仍使用 `8080`，不要删除该端口规则。

### 11.5 卸载后检查

- `docker ps -a` 中没有 `localdb-api-query-api-1`。
- `docker images` 中不再有需要清理的 LocalDB API 镜像。
- `ss -ltnp '( sport = :8080 )'` 不再显示本实例监听。
- 开发仓库、实时数据库和 MAC 绑定服务均正常。
