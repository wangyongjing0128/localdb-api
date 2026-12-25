# LocalDB API v0.1.0 部署记录

## 1. 部署结果

LocalDB API 已部署到 Ubuntu 24.04 服务器，并通过以下验证：

- Docker 容器状态为 `healthy`
- 本机健康检查通过
- Nginx 反向代理正常
- 公网健康检查通过
- 公网 Invoice Deletion Ratio 查询返回 `25.38`

### 访问地址

- 健康检查：<http://47.115.231.160/healthz>
- 删除比例查询：<http://47.115.231.160/api/v1/queries/invoice-deletion-ratio>
- OpenAPI 文档：<http://47.115.231.160/docs>

## 2. 部署架构

```text
公网用户
   │
   │ HTTP :80
   ▼
Nginx
   │ proxy_pass
   ▼
127.0.0.1:8000
   │
   ▼
LocalDB API Docker 容器
   │ 只读访问
   ▼
SQLite 数据库
```

部署版本：

```text
ghcr.io/wangyongjing0128/localdb-api:0.1.0
```

镜像架构和源提交：

```text
linux/amd64
bd3ff684939355812395bcaf6dbe66396f0a56e7
```

## 3. 部署目录

```text
/opt/localdb-api/
├── compose.yaml
├── deployment-config/
│   └── config.yaml
├── data/
│   ├── extend.db
│   ├── extend.db-wal
│   └── extend.db-shm
└── nginx.conf.example
```

部署采用极简方式：应用本体位于 Docker 镜像中，不需要在服务器保留源码、测试文件或构建环境。

## 4. 配置位置

### Query API 配置

宿主机文件：

```text
/opt/localdb-api/deployment-config/config.yaml
```

容器内文件：

```text
/config/config.yaml
```

### SQLite 配置

`config.yaml` 中：

```yaml
database:
  path: /data/extend.db
```

查询配置位于同一文件：

```yaml
queries:
  - id: invoice-deletion-ratio
    sql: |
      SELECT ...
```

查询 ID 与 URL 的对应关系：

```text
invoice-deletion-ratio
→ /api/v1/queries/invoice-deletion-ratio
```

### 路径映射

| 宿主机路径 | 容器内路径 | 用途 |
| --- | --- | --- |
| `/opt/localdb-api/deployment-config` | `/config` | YAML 配置 |
| `/opt/localdb-api/data` | `/data` | SQLite 与 WAL 文件 |

两个目录都以只读方式挂载到容器中。

## 5. 权限约定

容器使用非 root UID/GID `10001`。

当前配置目录和数据目录使用：

```text
目录：root:10001，2750
文件：root:10001，0640
```

如编辑器替换配置后改变了权限，需要恢复：

```bash
chgrp 10001 /opt/localdb-api/deployment-config/config.yaml
chmod 0640 /opt/localdb-api/deployment-config/config.yaml
```

## 6. Nginx 配置

当前配置文件：

```text
/etc/nginx/sites-available/localdb-api
```

启用链接：

```text
/etc/nginx/sites-enabled/localdb-api
```

核心转发关系：

```nginx
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_http_version 1.1;

    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

原默认站点已备份为：

```text
/etc/nginx/sites-available/default.backup.<时间戳>
```

修改 Nginx 配置后：

```bash
nginx -t
systemctl reload nginx
```

## 7. 服务管理

```bash
cd /opt/localdb-api
```

### 查看状态

```bash
docker compose ps
```

### 查看日志

```bash
docker compose logs --tail=100 query-api
```

### 修改 YAML 后重启

```bash
docker compose restart query-api
```

### 停止服务

```bash
docker compose down
```

### 启动服务

```bash
docker compose up -d
```

### 验证健康检查

```bash
curl --fail --silent --show-error http://127.0.0.1:8000/healthz
```

### 验证查询

```bash
curl --fail --silent --show-error \
  http://127.0.0.1:8000/api/v1/queries/invoice-deletion-ratio
```

## 8. SQLite WAL 注意事项

该数据库使用 WAL 模式。只读容器部署必须同时保留：

```text
extend.db
extend.db-wal
extend.db-shm
```

如果只挂载 `extend.db`，而目录又是只读的，SQLite 可能无法创建附属文件并出现：

```text
sqlite3.OperationalError: unable to open database file
```

处理时应同时部署 WAL 和 SHM 文件，并保持容器组 `10001` 对它们具有读取权限。不能简单删除这些文件后继续运行。

## 9. 当前安全边界

- 容器以非 root 用户运行。
- 配置和数据库目录以只读方式挂载。
- 应用仅监听 `127.0.0.1:8000`。
- 公网只接触 Nginx，不直接接触容器或 SQLite。
- 查询接口允许匿名访问，不提供数据库文件下载。

当前使用 **HTTP**。本次配置适用于测试和模拟生产部署；正式生产环境建议配置域名与 HTTPS，避免明文传输。

## 10. 本机卸载记录（2026-12-24）

本机已改为纯开发环境，已完成以下清理：

- 执行 `docker compose down`，移除本机 Query API 容器。
- 删除本机 `ghcr.io/wangyongjing0128/localdb-api:0.1.0` 镜像。
- 删除 `sites-available/localdb-api` 和 `sites-enabled/localdb-api`。
- 使用 `default.backup.20261221171915` 恢复 Nginx 默认站点，`nginx -t` 和 reload 均成功。
- 删除 `/opt/localdb-api` 部署目录。
- 确认 `/root/workspace/localdb-api` 开发仓库仍存在。

未清理且必须保留：开发仓库、GitHub Issues/PR/Release、GHCR 镜像和其他测试或生产环境。

本机 UFW 为 `inactive`，无需修改本机防火墙。仅为本机测试添加的 `0.0.0.0/0 → TCP 8080` 云安全组入方向规则已由用户删除，其他来源和其他端口规则保留。

## 11. Docker Engine 卸载记录

确认 GitHub Actions 已覆盖 Python 测试、Ruff、mypy、Compose 校验、镜像构建、容器冒烟、GHCR 发布和匿名拉取后，本机不再需要 Docker Engine。

卸载前已确认：没有容器、镜像、卷或构建缓存，Docker API 未监听公网端口。

执行了以下清理：

- 停止并禁用 `docker`、`docker.socket` 和 `containerd`。
- 使用 `apt remove` 移除 `docker.io`、`docker-compose-v2`、`containerd` 和 `runc`，释放约 344 MB。
- 自动移除不再需要的依赖。
- 删除残留的 `docker0`、`/var/lib/docker` 和 `/etc/docker`。
- 确认 `docker` 命令已移除，相关服务为 `inactive`，`docker0` 不存在。
- 确认 `/root/workspace/localdb-api` 开发仓库仍存在。

后续本机只承担源码开发职责，构建、测试、镜像和发布验证统一使用 GitHub Actions。
