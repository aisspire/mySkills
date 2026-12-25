# mySkills

这里收集了可在项目中使用的 AI 技能。用 Windows PowerShell 的 `getskill` 可以把单个技能或整套工作流链接到 Windows 或 WSL 项目。技能的能力、依赖和使用方式见各自的 `SKILL.md`。

[选择技能](#技能目录) · [安装与使用](#安装与使用) · [WSL 项目](#从-windows-powershell-安装到-wsl-ubuntu) · [高德配置](#高德查询与选址) · [数据库配置](#数据库只读网关)

## 技能目录

下表列出 Git 跟踪的技能。安装器会扫描本机的 [`.agents/skills/`](./.agents/skills/)，本地另存的技能也可能出现在选择列表里。

| 想完成的任务 | 选择的技能 |
| --- | --- |
| 给执行任务的模型编写或改写提示词 | [prompt-writing](./.agents/skills/prompt-writing/SKILL.md) |
| 设计、实现或审查前端界面，检查响应式布局与可访问性 | [ui-frontend-workflow](./.agents/skills/ui-frontend-workflow/SKILL.md) |
| 将本地参考图转成独立 HTML/CSS 插画，需要离线 Python 工具 | [image-to-css-art](./.agents/skills/image-to-css-art/SKILL.md) |
| 从代码、配置和测试还原后端业务流程，检查功能是否完整 | [functionality-check](./.agents/skills/functionality-check/SKILL.md) |
| 查询 PostgreSQL 结构、数据、执行计划和统计信息，需另行配置本机网关 | [database-schema-bootstrap](./.agents/skills/database-schema-bootstrap/SKILL.md) |
| 整理排查经验、复盘和可复用结论 | [experience-capture](./.agents/skills/experience-capture/SKILL.md) |
| 查询地点和周边设施、比较通勤路线、核实网页信息，按需评估租房区域与房源 | [rent-settle](./.agents/skills/rent-settle/SKILL.md) |

### 开发工作流套装

选择 `[set] ai-dev-workflow` 可一次安装以下六个技能。它们按任务独立触发，也可在选择器中单独安装。

| 任务 | 技能 |
| --- | --- |
| 创建、审查、合并或发布技能 | [skill-maintenance](./.agents/skills/ai-dev-workflow/skill-maintenance/SKILL.md) |
| 建立项目文档索引，核对文档与实现 | [project-docs-workflow](./.agents/skills/ai-dev-workflow/project-docs-workflow/SKILL.md) |
| 整理或核对后端接口文档和前端联调资料 | [api-doc-generation](./.agents/skills/ai-dev-workflow/api-doc-generation/SKILL.md) |
| 记录项目规则候选与重复问题，提出 AGENTS.md 修改建议 | [project-rules-maintainer](./.agents/skills/ai-dev-workflow/project-rules-maintainer/SKILL.md) |
| 按明确要求把延期需求记入 docs/BACKLOG.md | [backlog-capture](./.agents/skills/ai-dev-workflow/backlog-capture/SKILL.md) |
| 开发收尾时核对文档、汇总验证结果并拟定中文提交说明 | [project-closeout](./.agents/skills/ai-dev-workflow/project-closeout/SKILL.md) |

## 安装与使用

### 在 Windows PowerShell 中安装 getskill

安装器会检查 [fzf](https://github.com/junegunn/fzf)，缺失时默认尝试通过 winget 安装。它还会把 `getskill` 和辅助函数写入当前用户的 PowerShell profile。已有本地仓库时，直接在仓库根目录运行最后一条命令。

```powershell
git clone https://github.com/aisspire/mySkills.git
Set-Location .\mySkills
.\installer.bat
```

也可以直接调用安装脚本。以下命令跳过自动安装 fzf，如果环境缺少 fzf 会报告错误。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\src\install.ps1 -RepoRoot . -SkipFzfInstall
```

重开 Windows PowerShell，在**目标项目根目录**运行 `getskill`。输入名称筛选，按 Enter 安装当前项，按 Tab 多选后按 Enter 批量安装。`[skill]` 是单项，`[set]` 是套装。

| 命令 | 目标项目中的 `.agents/skills/` | 后续更新 |
| --- | --- | --- |
| `getskill` | Windows 创建目录联接，WSL 创建符号链接 | 共享源目录及其中的本地配置，源文件修改立即可见 |
| `getskill -c` | 递归复制目录，同名文件可能被覆盖 | 副本独立，后续需手动同步 |

**复制前检查本地文件。** `getskill -c` 会复制目录中的 `.env`、`tmp/` 等本地内容，Git 忽略规则不会过滤这些文件。需要独立分发时请从干净的仓库副本复制。若选择列表中出现 `rent-settle/tmp/` 下的参考项目，请选择顶层的 `rent-settle`。

更新安装器或移动仓库后，重新运行安装器并重开 PowerShell，让 profile 使用新的模板和源路径。

## 从 Windows PowerShell 安装到 WSL Ubuntu

在 Windows PowerShell 中进入目标发行版的项目目录，再运行同一条命令。把示例中的发行版、用户名和项目路径替换为实际值。

```powershell
Set-Location -LiteralPath '\\wsl.localhost\Ubuntu\home\ais\my-project'
getskill
```

支持 `\\wsl.localhost\` 和 `\\wsl$\` 两种路径。源仓库须能从目标发行版访问，例如挂载到 `/mnt/e` 的 Windows 盘。复制模式同样可用。仓库目前没有原生 Bash 版 `getskill`。

## 高德查询与选址

安装 `rent-settle` 后，可以直接在对话中指定技能和任务。

```text
$rent-settle 比较从南京南站到新街口的地铁、骑行和驾车时间，列出换乘次数和可查到的费用。
```

高德查询脚本使用 Python 3 标准库。要使用高德 Web 服务，可设置环境变量 `AMAP_API_KEY`，或在目标项目的 `.agents/skills/rent-settle/` 下将 [`.env.example`](./.agents/skills/rent-settle/.env.example) 复制为 `.env` 并填写同名字段。已有 `.env` 时直接编辑。非空环境变量优先。链接模式下，编辑 `.env` 会影响共享该技能的其他项目。

在目标项目根目录执行以下命令可检查是否读到了密钥。Windows 可将 `python3` 换成本机的 Python 3 启动命令。

```bash
python3 .agents/skills/rent-settle/scripts/amap.py --check
```

`configured` 为 `true` 表示已读到值，检查过程不联网。没有密钥时仍可使用已有网页工具核实公开信息。独立静态网页摘录脚本另需 Node.js、Playwright 和 Chromium。只有找房时才需要租房扩展。

[高德查询参数](./.agents/skills/rent-settle/references/amap.md) · [网页核验](./.agents/skills/rent-settle/references/browser.md) · [租房扩展](./.agents/skills/rent-settle/references/rental.md)

## 数据库只读网关

`getskill` 只安装技能文件。使用 `database-schema-bootstrap` 还需在运行 Codex 的环境中安装 v2 网关，配置 PostgreSQL 连接并为目标 Git 项目授权。原有三个结构工具继续可用。升级后，已授权并启用的连接还可通过 `query`、`explain` 和 `database_stats` 读取目标库中账号可见的数据、计划与统计。业务表在 SQL 中需带 schema，如 `public.orders`。网关不提供写入、管理命令或凭据接口。

要求已有 Python 3.11+。在本仓库根目录按平台选择安装命令。Windows 与 WSL/Linux 分别安装，独立管理运行时、连接凭据和授权。已有 Windows v1 安装的用户请先阅读[迁移说明](./tools/database-schema-bootstrap/README.md#v1-边界)，v2 不自动迁移旧凭据。

```powershell
.\tools\database-schema-bootstrap\install.ps1 -PythonPath 'C:\Path\to\python.exe'
```

```bash
sh ./tools/database-schema-bootstrap/install.sh --python /path/to/python3
```

安装器创建专用虚拟环境，配置 MCP 和 SessionStart。密码通过隐藏输入写入运行时的 `config/secrets.json`，该文件以明文保存。普通卸载保留连接、凭据与项目授权配置。

安装后按[安装与控制指南](./tools/database-schema-bootstrap/README.md#控制入口)依次添加连接、初始化目标项目、授权并启用连接，最后检查服务状态。网关的访问边界与接口见[服务端说明](./mcp/database-schema-bootstrap/README.md)。

## 仓库维护

- [installer.bat](./installer.bat) 调用 [src/install.ps1](./src/install.ps1)。安装脚本从 [profile.ps1](./profile.ps1) 提取函数名并更新托管代码块。函数命名、结构和同步要求见[规范](./规范.md)。
- [Codex 配置示例](./.codex/config.toml) 中的 Python 路径依赖本机环境。使用前请核对路径。[协作规则示例](./.codex/AGENTS.md) 包含 Windows 和 WSL 操作约定。
- UI 工作流的来源与许可见[第三方声明](./.agents/skills/ui-frontend-workflow/THIRD_PARTY_NOTICES.md)。选址技能的上游参考版本和许可见[来源说明](./.agents/skills/rent-settle/references/sources.md)。
