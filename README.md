# 归藏（Kura）

基于 `zaiwuli/immortal` 底座构建的私有媒体资源归档与管理服务，完整保留 `immortal` 原有全部功能、界面、表结构与定时任务体系，并增量集成 **AVdb 云端库同步** 能力。

## 增量特性

- **AVdb 云端库同步（`sync_avdb_library`）**：支持从 `li-peifeng/AVdb-Only`（GitHub / Gitee 双源）拉取加密资源包，使用 `pycryptodome` 流式 AES-256-GCM 解密并按批幂等入库。
- **多站点图床代理适配**：`img_proxy` 自动补全 `//` 协议头、动态生成来源 `Referer` 并支持网络重试。
- **增强检索**：资源库列表与磁链搜索支持空格分隔多关键词 `AND` 匹配与番号归一化匹配；PostgreSQL 启动时安全尝试启用 `pg_trgm` GIN 索引。
