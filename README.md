# 归藏（Kura）

私有媒体资源归档、订阅下载与 115 云解压管理服务。

## 核心特性

- **AVdb Sidecar 无头联动同步（`sync_avdb_library`）**：
  - 与官方 `leolitaly/avdb:latest` 组成双容器编排，**全程无需打开 AVdb 网页**；
  - 首次连接由 Kura 自动完成 AVdb 管理员初始化并加密托管凭证，自动同步 Kura 代理配置；
  - 同步任务自动驱动 AVdb 拉取上游资源包，随后以 SQLite 只读 URI（兼容 WAL）游标增量入库 Kura PostgreSQL（用户只需维护 1 个 PostgreSQL）；
  - 可在 Kura **设置 → 系统 → AVdb 同步引擎** 中一键测试/初始化连接、配置同步站点与代理。
- **115 云解压闭环**：两阶段云解压协议、递归目录扫描、CloudDrive2 下载监测联动与留存清理。
- **多站点图床代理适配**：`img_proxy` 自动补全 `//` 协议头、动态生成来源 `Referer` 并支持网络重试。
- **增强检索**：资源库列表与磁链搜索支持空格分隔多关键词 `AND` 匹配与番号归一化匹配；PostgreSQL 启动时安全尝试启用 `pg_trgm` GIN 索引。

## 快速部署

1. 复制并修改 [docker-compose.yml](docker-compose.yml) 中的 `DATABASE_URL` 与 `JWT_SECRET_KEY`。
2. 执行 `docker compose up -d` 启动 `kura` 与内网 `avdb` Sidecar。
3. 访问 `http://<NAS_IP>:8000` 登录 Kura，进入 **设置 → 系统 → AVdb 同步引擎** 点击「测试连接 / 初始化」，并在 **定时任务** 中启用或立即执行「AVdb 本地库同步」。
