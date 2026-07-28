<div align="center">

# 🧭 Semantic Migration Compiler

**把旧数据模型到新数据模型的业务映射，编译成可审核、可执行、可验证的 PostgreSQL 迁移包。**

[![CI](https://github.com/ZorIgn/Migration-Copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/ZorIgn/Migration-Copilot/actions/workflows/ci.yml)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![PostgreSQL 16–18](https://img.shields.io/badge/PostgreSQL-16%20%7C%2017%20%7C%2018-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Version](https://img.shields.io/badge/version-0.2.0--beta-C94A37)](CHANGELOG.md)
[![License](https://img.shields.io/badge/License-Apache--2.0-green.svg)](LICENSE)

[项目定位](#项目定位) · [应用场景](#应用场景) · [核心能力](#核心能力) · [架构](#系统架构) · [快速开始](#快速开始) · [安全边界](#安全边界) · [审计证据](#审计与质量证据)

</div>

---

## 项目定位

数据库迁移最危险的部分通常不是 `ALTER TABLE`，而是旧字段在新业务模型里**究竟应该表示什么**：

```text
orders.total DECIMAL（元）
        ↓ scale × 100 + HALF_UP
orders.amount_cents BIGINT（分）

orders.status = 2
        ↓ 人工确认的 enum/case 规则
payment_status = paid
shipping_status = shipped
```

传统 schema diff 能告诉你“列变了”，LLM 能生成一段“看起来合理”的 SQL；两者都不能证明业务映射经过审核、输入没有漂移、失败一定回滚、结果满足业务不变量。

Semantic Migration Compiler 的核心不是 AI 写 SQL，而是：

> **把人的业务决定固化为严格的 `MigrationPlan`，再像编译器一样生成迁移、验证、风险与恢复产物。**

它是一个本地优先、Git-native、人工审核驱动的迁移编译器，不是生产数据库搬运平台。规则引擎可完全独立运行，LLM 只能作为可关闭的候选建议层。

## 它解决什么问题

| 迁移中的真实问题 | 本项目的处理方式 |
|---|---|
| 字段名相似，但业务含义可能不同 | 名称、类型、约束、画像证据共同生成候选，不自动批准 |
| 金额、时区、枚举、主外键发生语义变化 | 版本化 typed transform，而不是任意 SQL 字符串 |
| 迁移 SQL 能执行，但结果可能是错的 | typed validation + 业务 invariant；必需验证失败时事务回滚 |
| 计划审核后又被修改 | 审批绑定 mapping、依赖、验证、schema/profile 指纹与编译器版本 |
| CSV 被悄悄替换 | 完整文件 SHA-256 绑定计划、run 和 bundle，加载前再次验证 |
| 工具忽略不支持的对象 | partition、view、trigger、routine、domain 等输出稳定 `BLOCKED` |
| 发布包被删文件或篡改 | required artifact set + manifest + SHA-256 三层一致性校验 |
| 工具误写生产库 | live PostgreSQL 仅只读；写执行器只使用内部 Testcontainers DSN |

## 应用场景

### 1. PostgreSQL 应用模型重构

- 字段重命名与安全类型转换；
- 金额元/分转换与明确舍入；
- 精确 enum/case 映射；
- 一张旧表拆成多个目标 `EntityMap`；
- UUIDv5 确定性 re-key 与跨 EntityMap FK remap；
- 主键、唯一键、外键和业务不变量验证；
- 生成迁移 SQL、验证 SQL、风险报告和受限 rollback。

适合应用版本升级、历史模型清理和离线 backfill。跨实例数据传输由 DBA 先装入同一 database/session 的 staging schema。

### 2. CSV / SaaS 导出导入 PostgreSQL

- 自动识别 encoding、delimiter、quote、NULL token 与字段类型；
- 有界画像、PII 标记、字段候选和本地预览；
- cast、enum、split、concat、日期等 typed transform；
- 无效行进入 quarantine，并由已审批阈值控制 release；
- CSV 本体不进入 bundle，只记录字节 SHA-256 与解析配置。

适合 CRM、ERP、电商和内部 SaaS 替换后的历史文件导入。

### 3. Git PR 中的迁移评审

`migration.yaml`、确定性 SQL、risk report、validation 与 checksums 可以进入 PR；`.semigrate/state.sqlite`、运行日志、凭据和原始 CSV 不进入 Git。后端工程师、数据工程师和 DBA 可以围绕同一份可执行中间表示协作。

## 核心能力

- **三类输入**：PostgreSQL 只读 introspection、PostgreSQL DDL、CSV。
- **稳定 IR**：`SchemaIR`、`DatasetProfile`、`MigrationPlan` 和 `BundleManifest`。
- **确定性候选**：RapidFuzz + 名称/类型/结构打分；画像真正进入 evidence 与审批上下文。
- **typed transforms**：copy、cast、constant、scale/round、concat、regex split、enum、case、datetime、source-table lookup、UUIDv5、FK remap、受限 scalar expression、ignore。
- **风险治理**：LOW / MEDIUM / HIGH / BLOCKED；用户可接受风险，不能降低系统等级或豁免 BLOCKED。
- **哈希审批**：任何 mapping、依赖、验证、schema/profile、reject policy 或 compiler 变化都会令审批 stale。
- **事务验证**：required validation 非零时在 `COMMIT` 前抛错；沙箱会在 rollback 后比较目标表行数。
- **安全 bundle**：固定产物集合、manifest 一致性、输入哈希、逐文件 SHA-256、untracked file 检测。
- **本地工作台**：loopback、随机 bearer token、无 cookie；展示 evidence、gate findings、stale decision 与编译结果。
- **模型可选**：核心工作流不需要 API key；实验性 OpenAI-compatible proposer 位于可选 `llm` extra。

## 系统架构

```mermaid
flowchart LR
    A["DDL / Read-only PostgreSQL / CSV"] --> B["SchemaIR"]
    A --> C["Bounded DatasetProfile"]
    B --> D["Deterministic Candidate Matcher"]
    C --> D
    D -. "optional, untrusted" .-> E["LLM Proposer"]
    D --> F["Human Review Workbench"]
    E --> F
    F --> G["MigrationPlan DSL"]
    G --> H["Risk & Approval Gate"]
    H --> I["PostgreSQL Compiler"]
    I --> J["Ephemeral PostgreSQL 16 / 17 / 18"]
    J --> K["Typed Validation + Rollback Probe"]
    K --> L["Content-addressed Bundle"]
    L --> M["Git PR / DBA / External CI"]
```

核心包骨架：

```text
src/semigrate/
├── inspectors/       PostgreSQL / DDL / CSV → SchemaIR
├── matching.py       确定性候选与证据
├── models.py         严格版本化公共类型
├── governance.py     风险、审批、stale 与 release gate
├── compiler.py       DSL → preflight/staging/migration/validation/rollback
├── sandbox.py        Testcontainers 执行与回滚探针
├── bundle.py         确定性产物、manifest 和完整性验证
├── llm.py            可选、fail-closed 的 proposal adapter
├── api.py            token-protected local API
└── web_dist/         随 Python 包发布的审核工作台
```

## 技术栈

| 层 | 技术 |
|---|---|
| Core / CLI / API | Python 3.12、Typer、FastAPI、Pydantic v2 |
| PostgreSQL | SQLAlchemy 2、psycopg 3、SQLGlot 静态检查、真实 PostgreSQL 最终裁决 |
| CSV / Profile | Python CSV、charset-normalizer、有界流式扫描 |
| Matching | RapidFuzz、自有确定性打分器 |
| Sandbox | Docker、Testcontainers、PostgreSQL 16/17/18 |
| Workbench | React 19、TypeScript、Vite |
| Quality | pytest、Hypothesis、Vitest、Pyright、Ruff、pip-audit、GitHub Actions |

## 快速开始

### 1. 安装

```bash
git clone https://github.com/ZorIgn/Migration-Copilot.git
cd Migration-Copilot
uv sync --all-extras --frozen
```

不需要 LLM 时也可以只安装核心与沙箱：

```bash
uv sync --extra sandbox --extra dev --frozen
```

### 2. PostgreSQL DDL → PostgreSQL

```bash
uv run semigrate inspect examples/ecommerce/source.sql \
  --kind ddl --postgres-major 17 -o source.schema.json

uv run semigrate inspect examples/ecommerce/target.sql \
  --kind ddl --postgres-major 17 -o target.schema.json

uv run semigrate plan source.schema.json target.schema.json \
  --id orders-v2 \
  --target-postgres-major 17 \
  -o semantic-migrations/orders-v2/migration.yaml

uv run semigrate gate semantic-migrations/orders-v2/migration.yaml
uv run semigrate approve semantic-migrations/orders-v2/migration.yaml \
  --all --reviewer you@example.com --acknowledge-high

uv run semigrate test semantic-migrations/orders-v2/migration.yaml \
  --docker \
  --setup-sql examples/ecommerce/setup.sql \
  --run-report .semigrate/artifacts/orders-v2/run-report.json

uv run semigrate bundle semantic-migrations/orders-v2/migration.yaml \
  --run-report .semigrate/artifacts/orders-v2/run-report.json \
  -o semantic-migrations/orders-v2/bundle

uv run semigrate verify semantic-migrations/orders-v2/bundle
```

`semigrate gate` 在未审批阶段退出码为 `3` 是预期行为。

### 3. CSV → PostgreSQL

```bash
uv run semigrate inspect examples/crm_import/customers.csv \
  --kind csv -o crm-source.json

uv run semigrate profile examples/crm_import/customers.csv crm-source.json \
  -o crm-profile.json

uv run semigrate inspect examples/crm_import/target.sql \
  --kind ddl --postgres-major 17 -o crm-target.json

uv run semigrate plan crm-source.json crm-target.json \
  --id crm-import \
  --profile crm-profile.json \
  --allowed-reject-count 1 \
  --target-postgres-major 17 \
  -o semantic-migrations/crm-import/migration.yaml

uv run semigrate approve semantic-migrations/crm-import/migration.yaml \
  --all --reviewer you@example.com \
  --acknowledge-high --acknowledge-reject-threshold

uv run semigrate verify-input \
  semantic-migrations/crm-import/migration.yaml \
  examples/crm_import/customers.csv

uv run semigrate test semantic-migrations/crm-import/migration.yaml \
  --docker \
  --setup-sql examples/crm_import/target.sql \
  --csv-path examples/crm_import/customers.csv \
  --run-report .semigrate/artifacts/crm-import/run-report.json
```

### 4. 启动本地审核工作台

```bash
uv run semigrate review
```

服务默认选择随机 loopback 端口并打印一次性 token URL。工作台的主界面是 schema route、mapping ledger、evidence、risk 和 approval，不是聊天框。

## CLI

```text
semigrate init
semigrate inspect
semigrate profile
semigrate plan
semigrate review
semigrate approve
semigrate gate
semigrate compile
semigrate test
semigrate bundle
semigrate verify
semigrate verify-input
```

退出码：

| Code | 含义 |
|---:|---|
| 0 | 成功 |
| 2 | 输入、DDL 或 DSL 无效 |
| 3 | 未审批、风险门或 BLOCKED |
| 4 | 编译或沙箱基础设施失败 |
| 5 | 验证失败 |
| 6 | schema/profile/input/bundle 漂移 |
| 7 | 安全策略违反 |

## Bundle 交付物

```text
migration.yaml
preflight.sql
staging.sql
load-template.psql
migration.sql
validation.sql
rollback.sql | rollback.md
risk-report.json
risk-report.html
profile-summary.json
run-report.json
manifest.json
checksums.sha256
execution.md
```

`preflight → staging/load → migration → validation` 必须在同一个 `psql` session 中运行。`preflight.sql` 获取 plan-derived advisory transaction lock；`validation.sql` 只有在所有 required check 通过后才提交。

Bundle 是校验和保护的内容寻址产物，不是密码学签名，也不证明作者身份。

## 安全边界

- PostgreSQL inspection 使用 `REPEATABLE READ READ ONLY`，并设置 statement、lock、idle timeout。
- live inspector 会显示连接是否仍拥有 selected schema 的写权限，但不会写入。
- 产品没有 `semigrate apply --url production...`，写执行器不接受用户提供的 DSN。
- CSV 原文和数据库凭据不会进入 Git bundle。
- scale factor 使用严格有限 Decimal；custom expression 禁止分号、DDL/DML、子查询、未声明列和 volatile function。
- 风险 HTML 对不可信字段转义；project/plan ID 有路径安全约束。
- 本地 API 精确 CORS、随机 bearer token、无 cookie、单项目写锁、stale lock 恢复。
- 远程 LLM 默认只得到稳定 alias、类型、关系和非原值结构；proposal 永远不能审批或执行。

详见 [安全模型](docs/security.md) 与 [外部执行契约](docs/execution.md)。

## 支持范围与明确限制

当前 v0.2.0 beta 正式支持 PostgreSQL 16/17/18、DDL 与本地 CSV。以下能力会 `BLOCKED` 或明确拒绝：

- partition、view/materialized view、trigger、function/procedure；
- domain、composite/range、自定义 collation 和 extension-managed schema；
- 多来源融合、模糊实体消歧、many-to-many、聚合迁移；
- lookup CSV（当前只支持同一 source connection 的精确 source-table lookup）；
- 命名时区转换（v0.2 仅编译 UTC/GMT，避免猜测 DST gap/fold）；
- 跨多个 source/target schema 的单一计划；
- JSON/array 结构重写（仅 identity copy 与无损 JSON→JSONB）；
- CDC、双写、零停机切换、跨实例 transport、生产自动 apply；
- 没有稳定 identity 时的 upsert、re-key、FK remap 和可复现抽样。

完整矩阵见 [v1 限制](docs/limitations.md)。这里的原则是：**无法证明安全时停止，不猜。**

## 审计与质量证据

2026-07-28 的完整审计覆盖产品定位、核心算法、CLI/API/Web、SQL 事务、bundle、隐私、并发与恢复：

- Python：35 个常规测试 + Docker-gated live PostgreSQL 集成测试；
- Web：3 个 Vitest domain tests，TypeScript production build；
- PostgreSQL：16、17、18 均通过 happy path、live introspection 与 validation failure rollback；
- benchmark：固定 ecommerce + CRM cases，简单字段 Top-1 accuracy 门为 ≥ 90%；
- 静态质量：Ruff、Pyright；
- release：GitHub Actions 包含 Python、Web、PG 16/17/18 matrix 与负向回滚验证。

审计中修复的关键问题包括“验证失败仍可能提交”“CSV 哈希未绑定”“bundle 可删文件绕弱校验”“scale factor SQL 注入面”“风险报告 XSS”“live inspector 漏对象/索引”“stale approval UI 状态错误”“前端测试脚本为空”等。

查看 [完整审计记录](docs/audit-2026-07-28.md)。

## 项目结构

```text
Migration-Copilot/
├── src/semigrate/              Python core、CLI、API、packaged Web
├── web/                        React 审核工作台源码
├── tests/                      unit、property、API、bundle、Docker integration
├── benchmarks/v1/              固定 cases 与 ground truth
├── examples/                   ecommerce、CRM CSV、multitenant、blocked
├── semantic-migrations/        可进入 Git 的 reviewed plans
├── docs/                       架构、安全、DSL、执行契约、ADR 与审计
└── .github/workflows/ci.yml    Python/Web/PG matrix
```

## 文档

- [Architecture](docs/architecture.md)
- [MigrationPlan DSL](docs/migration-dsl.md)
- [Security Model](docs/security.md)
- [External Execution Contract](docs/execution.md)
- [v1 Limitations](docs/limitations.md)
- [Audit Review — 2026-07-28](docs/audit-2026-07-28.md)
- [ADR: Local-first / no production apply](docs/adr/0001-local-first-no-production-apply.md)
- [ADR: Versioned MigrationPlan IR](docs/adr/0002-versioned-migration-plan-ir.md)
- [ADR: Sandbox-attested bundles](docs/adr/0003-sandbox-attested-bundles.md)

## License

[Apache-2.0](LICENSE)

---

<div align="center">

**Semantic Migration Compiler 不替人决定业务含义。它负责发现需要决定的地方，把人的决定编译成迁移程序，并验证程序是否满足这些决定。**

</div>
