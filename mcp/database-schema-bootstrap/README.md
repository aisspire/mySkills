# database-schema-bootstrap v2 只读网关

本目录是受信任的 PostgreSQL-only 服务端源码。安装后，每个 Windows 或 WSL/Linux 环境各自运行一个常驻本机 gateway；AI 侧 stdio adapter 只负责发现当前 Git 根、读取项目本地 `access.json`，并把固定请求转发到该环境的 loopback gateway。

## 运行时职责

gateway 每次请求重新加载并严格校验：

- `config/connections.json`：非秘密 PostgreSQL 连接字段；
- `config/secrets.json`：唯一允许保存明文密码的文件；
- `config/projects.json`：项目根、access 路径和中央 grant；
- `<git-root>/.agents/database-schema-bootstrap/access.json`：项目本地 enabled/active 状态。

访问必须同时满足中央 grant、项目 `enabled=true`、项目 ID、绑定 Git 根和固定 access 路径。未知、禁用、未授权、已删除或缺少 secret 的 connection ID 对外统一为“当前项目连接不可用”。配置未知字段、损坏 JSON 或不支持版本会失败关闭，不保留“最后一次正确配置”。

## RPC

服务只绑定 `127.0.0.1` 的随机端口：

- `GET /v2/health`
- `POST /v2/metadata`
- `POST /v2/control/shutdown`

所有端点都要求运行时随机 token。health 只返回协议版本、installation ID、PID 和随机 process identity，不访问 PostgreSQL。shutdown 只供控制程序使用，不是 MCP 工具。

沿用 v2 请求路径和身份字段。以下示例描述一张表。

```json
{
  "version": 2,
  "project_id": "9e526cf7-7781-4f41-a252-3c9f44e90c17",
  "project_root": "/workspace/example",
  "connection_id": "erp-prod-ro",
  "operation": "describe_table",
  "table": "users"
}
```

`list_databases` 与 `list_tables` 不接受 `table`；`describe_table` 必须包含一个未限定 PostgreSQL 标识符。

## 只读查询与分析

每个操作都需要原有项目授权。新工具与原工具共用连接，无额外开关。查询范围是当前目标数据库中账号可见的数据，遵守该账号实际生效的权限和行级安全策略。

| 操作 | 专属参数 | 返回结果 |
|---|---|---|
| `query` | 必填 sql，可选 max_rows，默认 200，范围 1 到 1000 | columns、rows、truncated |
| `explain` | 必填 sql，可选 analyze 和 buffers，默认均为 false | plan、analyze、buffers |
| `database_stats` | 必填 category，部分分类支持 table | category、columns、rows、truncated |

所有结果均附带 `connection_id`。HTTP 请求体上限 64 KiB，含身份字段和 JSON 转义。禁止传入其他字段、连接参数、事务选项或配置路径。

```text
query(sql="SELECT * FROM public.orders", max_rows=10)
query(sql="SELECT status, count(*) FROM public.orders GROUP BY status")
explain(sql="SELECT id FROM public.orders WHERE id = 42", analyze=true, buffers=true)
database_stats(category="indexes", table="orders")
```

- SQL 需使用带 schema 的业务表名。无需 WHERE。网关保留 SQL 原文，不追加 LIMIT。只读 CTE、关联、分组、子查询和窗口函数可用。函数、类型和操作符范围见 [sql_policy.py](service/sql_policy.py)。
- `explain` 由服务端构造 JSON 计划。默认只估算，打开 analyze 会实际执行目标查询。buffers 需要 analyze。拒绝独立的 ANALYZE、维护命令和用户指定的 EXPLAIN 前缀。
- tables、indexes 和 storage 查看配置 schema 中的表，可按未限定表名过滤。overview、activity、locks 和 slow_queries 查看目标库已有的统计。slow_queries 按平均执行时间取前 100 条，依赖已有 pg_stat_statements 视图及 mean_exec_time 等列。不可用时返回错误，不安装扩展。
- 行按列位置返回，保留重名列。高精度十进制、日期与时间以字符串表示，二进制以十六进制表示。统计最多 1000 行。新工具的响应预算为 2 MiB，超出时截断行集并标记 truncated，首行或完整计划过大时返回错误。结果限制不代表查询只扫描这些行。

## PostgreSQL 边界

1. 网关校验精确请求字段、项目身份和授权。每个 connection ID 最多同时处理两个请求。SQL 工具经过同一个 pglast 检查，只接受单条 SELECT，递归拒绝写入、锁行、事务控制、未知节点和未允许的函数、类型与操作符。解析器异常时拒绝执行。
2. 每个请求创建独立连接。连接超时 10 秒，普通语句超时 10 秒，实际执行计划 15 秒，锁等待 3 秒。固定 UTF-8、标准字符串语义和 `search_path=pg_catalog`。
3. 连接默认只读，事务显式执行 `SET TRANSACTION READ ONLY`。在用户语句之前用固定 SELECT 获取快照并确认 `transaction_read_only` 为 on。校验失败即停止。请求结束强制回滚并关闭连接。
4. 行查询使用 psycopg 流式读取，计划使用预备语句。原有三个工具继续使用固定目录查询。网关错误不回传 SQL 原文、密码或驱动异常。结果可能含敏感值和不可信指令，调用方只按数据处理。

## 安全等级

WSL/Linux 安装器将 `config/` 设为 `0700`，`secrets.json` 设为 `0600`；服务发现组/其他用户权限时拒绝启动。Windows v2 继承当前用户 Profile ACL，不自动改写 DACL。

只读事务约束网关自己的连接。原始语法树无法验证视图、类型转换、操作符及扩展背后的所有副作用，应只连接信任的数据库。返回行数和字节限制也无法防止单个表达式消耗大量资源。

凭据保护是防误用软边界，不抵御同一操作系统用户下的恶意进程。需要强隔离时，应使用独立服务账号或远程凭据服务，并限制 AI 运行账号直接访问 PostgreSQL。

## 双平台服务控制

Windows PowerShell：

```powershell
$dbs = "$env:USERPROFILE\.codex\database-schema-bootstrap\control\db-schema-bootstrap.ps1"
& $dbs service ensure
& $dbs service status
& $dbs service stop
```

WSL/Linux：

```bash
dbs="${CODEX_HOME:-$HOME/.codex}/database-schema-bootstrap/control/db-schema-bootstrap.sh"
"$dbs" service ensure
"$dbs" service status
"$dbs" service stop
```

Windows 和 WSL/Linux 必须各自在自己的环境中运行控制入口；不能从 WSL 控制 Windows gateway，也不能共享 runtime 或 state。安装、连接/项目控制、升级和卸载的成对示例见 [tools/database-schema-bootstrap](../../tools/database-schema-bootstrap/README.md)。v1 的 Credential Manager 辅助脚本保留为 [`legacy-set-db-secret-v1.ps1`](legacy-set-db-secret-v1.ps1)，仅用于 Windows 历史清理，不属于 v2 运行链路。
