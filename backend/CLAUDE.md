# CLAUDE.md

项目上下文，用于 AI Agent 理解和操作本项目。

---

## 项目概述

**本项目**是一个**媒体订阅与下载管理系统**。用户通过订阅规则从多个来源自动抓取内容，匹配后推送到下载器进行下载，并通过推送渠道通知用户。

---

## 技术栈

- **框架**: FastAPI + SQLAlchemy + uvicorn
- **数据库**: PostgreSQL（通过 `app.env` 配置）
- **代理**: 支持 FlareSolverr 绕过反爬
- **AI 集成**: Page Agent（通过第三方 LLM 实现内容分析）

---

## 目录结构

```
app/
├── api/                    # API 路由层
│   ├── v1/                 # REST API 端点
│   └── services/          # 业务逻辑服务
├── core/                   # 核心配置和数据库
├── enums/                  # 枚举定义
├── models/                 # 数据库模型
├── modules/                # 外部集成模块
│   ├── ai_bot/            # AI Bot
│   ├── crawler/            # 爬虫模块
│   ├── discord_bot/        # Discord 机器人
│   ├── downloadclient/     # 下载器客户端
│   ├── mediaserver/        # 媒体服务器 (Emby/Jellyfin/Plex)
│   ├── notification/       # 推送通知 (WeChat/Telegram/Discord)
│   ├── tg_bot/             # Telegram 机器人
│   └── wecom_bot/          # 企业微信机器人
├── scheduler/             # 定时任务调度器
├── schemas/                # Pydantic 数据模型
└── utils/                  # 工具函数
```

---

## 核心概念

### 1. 文章 (Article)
从各个来源抓取的媒体条目，包含标题、分类、大小等信息。

### 2. 过滤器 (Filter)
定义匹配规则，包括：
- `keyword` — 关键词
- `regex` — 正则表达式
- `resolution` — 分辨率 (8K/4K/1080p)
- `subtitle` — 字幕语言
- `mosaic` — 马赛克类型 (有码/无码/流出等)
- `min_size` / `max_size` — 文件大小范围

### 3. 规则 (Rule)
自动订阅的规则，包含一个过滤器和一个或多个订阅。

### 4. 订阅 (Subscribe)
用户订阅配置，支持按演员 (Cast) 或综合条件订阅。

### 5. 优先级 (Priority)
下载任务的优先级排序。

### 6. 排名 (Rank)
演员/影片的热门排名。

---

## API 路由

| 路径 | 端点 | 说明 |
|------|------|------|
| `/api/v1/articles` | Article | 文章管理 |
| `/api/v1/users` | User | 用户管理 |
| `/api/v1/config` | Config | 系统配置 |
| `/api/v1/tasks` | Task | 任务管理 |
| `/api/v1/filters` | Filter | 过滤器管理 |
| `/api/v1/rules` | Rule | 规则管理 |
| `/api/v1/subscribes` | Subscribe | 订阅管理 |
| `/api/v1/priorities` | Priority | 优先级管理 |
| `/api/v1/download-log` | DownloadLog | 下载日志 |
| `/api/v1/tokens` | Token | API Token |
| `/api/v1/page-agent` | PageAgent | AI Page Agent 配置 |
| `/api/v1/movies` | Movie | 影片管理 |
| `/api/v1/casts` | Cast | 演员管理 |
| `/api/v1/rank` | Rank | 排名 |
| `/api/v1/sql` | SQL | SQL 执行 |
| `/api/v1/logs` | Log | 日志查看 |
| `/api/v1/img-proxy` | ImgProxy | 图片代理 |
| `/api/v1/wecom-bot` | WeComBot | 企业微信推送 |

---

## 配置键值

### 下载器 (Downloader.*)
| 键值 | 客户端 |
|------|--------|
| `Downloader.qbittorrent` | QBitTorrent |
| `Downloader.transmission` | Transmission |
| `Downloader.thunder` | 迅雷 |
| `Downloader.clouddrive` | CloudDrive |

### 推送器 (Notification.*)
| 键值 | 渠道 |
|------|------|
| `Notification.wechat` | 微信 |
| `Notification.telegram` | Telegram |
| `Notification.discord` | Discord |

### 媒体服务器 (MediaServer.*)
| 键值 | 服务 |
|------|------|
| `MediaServer.emby` | Emby |
| `MediaServer.jellyfin` | Jellyfin |
| `MediaServer.plex` | Plex |

### 系统配置 (SystemConfig.*)
| 键值 | 说明 |
|------|------|
| `SystemConfig` | 系统主配置 |
| `PageAgentConfig` | AI Page Agent 配置 |
| `TGBotConfig` | Telegram Bot 配置 |
| `DiscordBotConfig` | Discord Bot 配置 |
| `WeComBotConfig` | 企业微信 Bot 配置 |
| `SubscribePreferenceConfig` | 订阅偏好配置 |

---

## AI Page Agent

通过配置第三方 LLM API 实现内容分析：
- `enabled` — 开关
- `base_url` — API 地址
- `api_key` — API 密钥
- `model` — 模型名称
- `language` — 界面语言
- `max_agent_rounds` — 最大迭代轮数 (1-10)

使用场景：当订阅匹配到文章时，可调用 Page Agent 进行内容摘要或进一步处理。

---

## 服务启动

```bash
cd C:/Users/oreki/PycharmProjects/article
python -m app.main
```

服务地址: `http://127.0.0.1:8000`

---

## 数据库

- PostgreSQL，连接信息通过 `app.env` 配置
- 模型定义在 `app/models/`
- 启动时自动同步 schema（`sync_schema`）

---

## 常见操作

### 新增 API 端点
1. 在 `app/api/v1/` 下创建路由文件
2. 在 `app/api/services/` 下实现业务逻辑
3. 在 `app/api/__init__.py` 的 `ROUTER_SPECS` 中注册

### 新增下载器客户端
1. 在 `app/modules/downloadclient/` 下实现客户端类
2. 在 `app/api/__init__.py` 的 `DOWNLOAD_CLIENT_SPECS` 中注册

### 新增推送渠道
1. 在 `app/modules/notification/` 下实现推送类
2. 在 `app/api/__init__.py` 的 `PUSHER_SPECS` 中注册

---

## 环境变量

| 变量 | 说明 |
|------|------|
| `DATABASE_URL` | 数据库连接 URL |
| `PROXY` | 代理地址 |
| `FLARE_SOLVERR_URL` | FlareSolverr 地址 |
| `JAVDB_API_HOST` | JAVDB API 地址 |
| `POSTGRES_*` | PostgreSQL 连接参数 |

---

## 架构约束

本项目通过 Harness Engineering 的"架构约束"护栏来维持代码结构健康。

### 分层依赖规则

```
api/v1/*  →  api/services/*  →  models/*
                         ↘  modules/*
```

- **api/v1** 只能导入 `api/services`，禁止直接导入 `models` 或 `modules`
- **api/services** 可以导入 `models` 和 `modules`

### 安全规则

- 禁止使用 `exec()`、`eval()`、`compile()`
- SQL 查询必须使用参数化查询，禁止字符串拼接

### 注册约束

新增模块后必须正确注册：

| 模块类型 | 注册位置 | 格式 |
|----------|----------|------|
| API 路由 | `ROUTER_SPECS` | `('app.api.v1.xxx', '/api/v1/xxx', ['tag'])` |
| 下载器 | `DOWNLOAD_CLIENT_SPECS` | `DownloadClientEnum.XXX.value: ('app.modules.downloadclient.xxx', 'ClassName')` |
| 推送器 | `PUSHER_SPECS` | `PusherEnum.XXX.value: ('app.modules.notification.xxx', 'ClassName')` |

### 架构检查

项目已配置 pre-commit 钩子 (`scripts/check_architecture.py`)，会在提交前自动运行架构检查。

```bash
# 手动运行检查
python scripts/check_architecture.py

# 或通过 pre-commit
pre-commit run --all-files

# 跳过钩子提交（不推荐）
git commit --no-verify -m "message"
```

---

## 反馈循环

本项目通过 Harness Engineering 的"反馈循环"护栏来验证操作结果和防止错误传播。

### 反馈验证服务

位于 `app/api/services/feedback_service.py`，提供以下验证函数：

| 函数 | 用途 |
|------|------|
| `validate_filter_regex()` | 验证正则表达式是否有效 |
| `validate_filter_consistency()` | 检查过滤器条件是否一致（如大小范围是否合理） |
| `dry_run_filter_on_articles()` | 用过滤器测试样例文章，验证匹配逻辑 |
| `validate_download_params()` | 验证下载参数（URL 协议、路径安全等） |
| `validate_page_agent_response()` | 验证 Page Agent 输出格式是否正确 |
| `validate_rule_before_activation()` | 规则激活前的全面检查 |

### 使用场景

**1. 规则变更前**
```python
from app.api.services.feedback_service import validate_rule_before_activation

result = validate_rule_before_activation(rule)
if not result.passed:
    raise ValueError(f"规则验证失败: {result.errors}")
```

**2. 下载任务创建前**
```python
from app.api.services.feedback_service import validate_download_params

result = validate_download_params(torrent_url=url, save_path=path)
if not result.passed:
    return error(message=f"参数错误: {result.errors}")
```

**3. 过滤器保存前**
```python
from app.api.services.feedback_service import validate_filter_regex, validate_filter_consistency

regex_result = validate_filter_regex(filter.regex)
consistency_result = validate_filter_consistency(filter)
if regex_result.errors or consistency_result.errors:
    raise ValueError("过滤器配置错误")
```

### 验证结果格式

所有验证函数返回 `FeedbackResult` 对象：

```python
{
    "passed": bool,      # 是否通过
    "errors": [...],     # 错误列表（导致失败）
    "warnings": [...]    # 警告列表（不影响结果但需关注）
}
```

---

## 熵管理

本项目通过 Harness Engineering 的"熵管理"护栏来防止项目腐化。

### 检测内容

位于 `scripts/entropy_manager.py`，检测以下熵增问题：

| 检测项 | 说明 |
|--------|------|
| Orphan Routes | api/v1 下存在但未注册到 ROUTER_SPECS 的路由 |
| Orphan DownloadClients | modules/downloadclient 下存在但未注册的下载器 |
| Orphan Notifiers | modules/notification 下存在但未注册的推送器 |
| Stale Configs | 数据库中存在但代码中已不使用的配置键 |

### 运行检测

```bash
# 手动运行
python scripts/entropy_manager.py

# 通过 pre-commit（每次提交自动运行）
pre-commit run --all-files
```

### 清理建议

发现孤立模块时，有两种处理方式：

1. **注册**：如果模块是有用的，在对应的 SPECS 中添加注册
2. **删除**：如果模块已废弃，直接删除代码文件
