# CLAUDE.md

项目上下文，用于 AI Agent 理解和操作本项目。

---

## 项目概述

**本项目**是**媒体订阅与下载管理系统的前端管理后台**。基于 React 19 + Vite 7 构建，使用 shadcn/ui 组件库，为后端服务提供 Web UI 界面。

后端服务地址: `http://127.0.0.1:8000`（见 `C:\Users\oreki\PycharmProjects\article`）

---

## 技术栈

- **框架**: React 19.2.3 + TypeScript
- **构建工具**: Vite 7
- **路由**: TanStack Router v1
- **状态管理**: Zustand v5
- **组件库**: shadcn/ui + Radix UI
- **HTTP 客户端**: Axios
- **表单**: React Hook Form + Zod
- **样式**: Tailwind CSS v4
- **图表**: ECharts + Recharts
- **AI 集成**: page-agent SDK

---

## 目录结构

```
src/
├── api/                    # API 调用模块（按功能分组）
│   ├── articles.ts        # 文章相关 API
│   ├── auth.ts            # 认证 API
│   ├── cast.ts            # 演员 API
│   ├── config.ts          # 配置 API
│   ├── download-log.ts    # 下载日志 API
│   ├── filter.ts          # 过滤器 API
│   ├── log.ts             # 日志 API
│   ├── movie.ts           # 影片 API
│   ├── page-agent.ts      # Page Agent API
│   ├── priority.ts        # 优先级 API
│   ├── rank.ts            # 排名 API
│   ├── rule.ts            # 规则 API
│   ├── sql.ts             # SQL 执行 API
│   ├── subscribe.ts       # 订阅 API
│   ├── subscribe-preference.ts  # 订阅偏好 API
│   ├── task.ts            # 任务 API
│   ├── token.ts           # Token API
│   └── user.ts            # 用户 API
├── components/            # 通用组件
├── config/                # 配置文件
├── context/               # React Context
├── features/              # 功能模块（按后端 API 对应）
├── hooks/                 # 自定义 Hooks
├── lib/                   # 工具库
├── routes/                # 路由配置
├── stores/                # Zustand 状态管理
└── styles/                # 全局样式
```

---

## 功能模块 (features)

| 模块 | 说明 |
|------|------|
| `articles` | 文章管理 |
| `auth` | 认证模块 |
| `dashboard` | 仪表盘 |
| `download-log` | 下载日志 |
| `errors` | 错误处理 |
| `rank` | 排名管理 |
| `settings` | 系统设置 |
| `sub-config` | 订阅配置 |
| `subscribes` | 订阅管理 |
| `tasks` | 任务管理 |
| `tokens` | Token 管理 |

---

## API 路由（前端 -> 后端）

前端通过 Axios 调用后端 API，与后端 `CLAUDE.md` 中的路由对应：

| 前端模块 | 后端路径 | 说明 |
|----------|----------|------|
| articles | `/api/v1/articles` | 文章管理 |
| auth | `/api/v1/users` | 用户认证 |
| cast | `/api/v1/casts` | 演员管理 |
| movie | `/api/v1/movies` | 影片管理 |
| filter | `/api/v1/filters` | 过滤器 |
| rule | `/api/v1/rules` | 规则 |
| subscribe | `/api/v1/subscribes` | 订阅 |
| task | `/api/v1/tasks` | 任务 |
| download-log | `/api/v1/download-log` | 下载日志 |
| priority | `/api/v1/priorities` | 优先级 |
| rank | `/api/v1/rank` | 排名 |
| token | `/api/v1/tokens` | Token |
| page-agent | `/api/v1/page-agent` | Page Agent |
| sql | `/api/v1/sql` | SQL 执行 |
| log | `/api/v1/logs` | 日志查看 |
| config | `/api/v1/config` | 系统配置 |

---

## 认证

使用 Clerk 进行用户认证。相关配置在 `src/api/auth.ts`。

---

## 开发命令

```bash
# 安装依赖
pnpm install

# 开发模式
pnpm dev

# 构建生产版本
pnpm build

# 代码检查
pnpm lint

# 格式检查
pnpm format:check

# 格式化代码
pnpm format
```

---

## 环境变量

| 变量 | 说明 |
|------|------|
| `VITE_API_BASE_URL` | 后端 API 地址 |

---

## 常见操作

### 新增 API 调用
1. 在 `src/api/` 下创建或扩展对应的功能模块文件
2. 使用 `axios` 或已有 `request` 封装

### 新增页面/路由
1. 在 `src/features/` 下创建功能模块
2. 使用 TanStack Router 定义路由
3. 路由会自动生成到 `routeTree.gen.ts`

### 新增 UI 组件
1. 优先使用 shadcn/ui 组件：`npx shadcn@latest add [component]`
2. 组件放在 `src/components/` 下

---

## 注意事项

- 使用 `pnpm` 作为包管理器
- 代码格式化使用 Prettier，配置在 `.prettierrc`
- ESLint 配置在 `eslint.config.js`
- 生产构建会使用 Vite PWA 插件
