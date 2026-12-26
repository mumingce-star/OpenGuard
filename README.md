# OpenGuard v3.8.0

OpenGuard 是面向开发团队的本地优先开源合规与证据溯源工作台。它从项目输入中发现资源和依赖，关联许可证、声明用途和原文证据，并将研判、合规分发归档与多项目组合治理固定为可复核的版本。

本包提供本机 `TEST_ONLY` 运行环境。版本和产品树见 [VERSION.json](VERSION.json)，文件校验见 [FILE_HASHES.json](FILE_HASHES.json)，实测范围见 [VALIDATION.md](VALIDATION.md)。这是本地里程碑，远程发布状态以 `VERSION.json` 为准。

## v3.8.0 本地冻结

扩展 uv、Poetry、Pipenv、Composer、NuGet 和 vcpkg 的离线解析。工作台可按来源和包生态筛选，并把同一项目根的版本冲突带入组合趋势、整改清单、SARIF、分发包和提交门禁。

| 输入 | 检查方式 |
| --- | --- |
| `uv.lock`、`poetry.lock`、`Pipfile.lock` | 将 PyPI 锁定记录与同目录声明对照。跳过 uv 虚拟包，保留 Poetry 组和 Pipenv 哈希摘要 |
| `composer.json`、`composer.lock` | 核对 PHP 项目根、依赖与开发依赖。多个许可选项按 SPDX 的 OR 关系解释 |
| `packages.lock.json` | 按 NuGet 包 ID 和解析版本归并多目标框架，保留各自证据，排除内部 Project 引用 |
| `vcpkg.json` | C/C++ 依赖明确固定版本时输出带版本的 generic PURL。仅有基线或下限时保留版本缺口 |

`scan --format json` 在新坐标上附加 `package_type`，取值 composer、nuget 或 generic。原扫描契约沿用既有枚举，PHP、.NET 与 C/C++ 的 ecosystem 仍为 unknown。CycloneDX 1.5 和 SPDX 2.3 导出保留原生 PURL。到「资源清单」查看证据来源和版本冲突，再到「风险中心」指定分发目标。未知版本、动态来源或缺失许可均需按原件复核。

单个锁文件最多读取 2 MiB，检查至多 4,096 个节点、16,384 条引用和 48 层嵌套。遇到不同大小写或 Unicode 等价拼写的父目录指向同一位置时，拒收 ZIP 或 Git 树，避免错配子项目。

工程提交 `285ffb0bd756ff9c9b4bd1300132cd44ce16f17f` 已完成 GitHub OpenGuard CI [Run 51949628717](https://github.com/mumingce-star/OpenGuard/actions/runs/51949628717)，第 1 轮有效结果 4/4。本地候选包包含 1,125 个跟踪文件，Web 已预构建为 8 件，共 1,691,534 B。复核范围见 [验证记录](VALIDATION.md)。

### 复核一个多生态仓库

下面的命令从项目目录生成带有证据坐标的报告，按相同用途生成分发包，再分别核对内容完整性和分发条件。示例把 MIT 作为拟采用的分发目标，实际使用时请按项目情况选择。

```sh
python3.12 -B openguard.py scan ./my-project --usage distributed --target-license MIT --format json --output current.json
python3.12 -B openguard.py bundle ./my-project --usage distributed --target-license MIT --output materials.zip
python3.12 -B openguard.py verify-bundle materials.zip --format json
python3.12 -B openguard.py verify-bundle materials.zip --strict
```

完整性核对覆盖九个成员、内部摘要及跨格式记录。它无法单独确认发布者身份。严格模式还会检查分发就绪状态，阻断时返回 1。需要审查代码变化时，在有完整历史的本地 Git 仓上执行如下命令。

```sh
python3.12 -B openguard.py diff-gate ./my-project --base HEAD~1 --head HEAD --usage distributed --target-license MIT --pr-comment review.md
```

## v3.7.0 历史里程碑

离线核验九成员分发包，按扫描时间查看项目变化和豁免到期情况，导出整改工单。Git 变更门禁只读比较两个本地提交，支持生成 PR 评审摘要。

对 CLI 或工作台导出的分发材料使用 `verify-bundle`。在「项目组合」切换总览、合规趋势与豁免整改三个页签，按项目、优先级和领域定位待处理项。

工程提交 `cac7f8d0fdc3fbe1e30bd6d911611c8d5367fc85` 已完成 GitHub OpenGuard CI [Run 51944275328](https://github.com/mumingce-star/OpenGuard/actions/runs/51944275328)，第 1 轮有效结果 4/4。本地候选包包含 1,122 个跟踪文件，Web 已预构建为 8 件，共 1,677,908 B。复核范围见 [验证记录](VALIDATION.md)。

## v3.6.0 历史里程碑

OpenGuard v3.6.0 的工程提交（`d6f46b8346718d5b3a2d02a2270eaa8a2ca431f6`）已通过官方 OpenGuard CI（[Run 51802781321](https://github.com/mumingce-star/OpenGuard/actions/runs/51802781321) `4/4 success`，Attempt 1 `3/4` 后 `macos-latest` 因托管池容量取消 `runner_id=0/steps=0`，单次 `rerun-failed-jobs` Attempt 2 全绿）。八份预构建 Web 产物共 1,503,502 B，独立终验状态见版本元数据。 [验证记录](VALIDATION.md)

- **确定性合规分发归档包（Compliance Distribution Bundle）。** 新增离线命令行子命令 `openguard.py bundle`（支持 `--fail-on-blocked` 退出码 `1` 与原子独占写）及账号隔离接口 `GET /api/v1/scans/{scan_id}/distribution-bundle`（`format=zip|preview`）。单包固定产出 9 份确定性成员（`COMPLIANCE_MANIFEST.json`、`THIRD_PARTY_NOTICES.txt`、`sbom.cyclonedx.json`、`sbom.spdx.json`、`findings.sarif.json`、`AI_ASSETS_DISCLOSURE.md`、`SOURCE_HEADERS_SUMMARY.md`、`CONTAINER_AUDIT.md`、`BUNDLE_SHA256SUMS`），支持 `shasum -a 256 -c BUNDLE_SHA256SUMS` 离线自检；`THIRD_PARTY_NOTICES.txt` 严守零编造红线，缺失上游原文显式列入「待人工补齐上游全文清单」；前端报告页与概览页集成下载与 `Content-Digest` SHA-256 强校验。
- **多项目组合合规治理（Portfolio Compliance Governance）。** 新增账号隔离接口 `GET /api/v1/portfolio/overview` 与 `GET /api/v1/portfolio/export`（JSON / Markdown，强制 `Content-Digest` 摘要校验）、独立工作台路由 `/app/portfolio`（「项目组合」，侧边栏 16 项入口）以及无头命令行 `openguard.py portfolio`（支持多目录、`--manifest`、`--reports`，上限 64 个项目，统一导出 JSON / Markdown / SARIF 2.1.0）。支持 `latest_per_project` 去重与 `all_scans` 全量视图、按风险等级/四合规域/关键词筛选及跨项目风险热点与全局许可证分布可视化，空账号（`0` 项目、`policy_pass_rate: null`）与 `WAIVED` 策略状态全路径兼容。
- **全量清零 9 条构建/测试期 Dependabot 安全告警。** 按授权仅升级构建/测试期依赖：`pytest 8.4.2 → 9.0.3`、`vite 8.2.2 → 8.4.6`、`source-map-js 1.2.1 → 1.3.0`，零新增运行时依赖；规范 61 项受保护清单中除该 2 份授权锁文件外，其余 `59/59` 核心保护文件逐字节保持不变。

## v3.5.0 历史里程碑

OpenGuard v3.5.0 的工程提交（`74ddec02c3ace6bfa2a599db7b7bc8612d7238c5`）已通过官方 OpenGuard CI（[Run 51732608466](https://github.com/mumingce-star/OpenGuard/actions/runs/51732608466) 首轮 4/4）。八份预构建 Web 产物共 1,644,178 B，独立终验状态见版本元数据。 [验证记录](VALIDATION.md)

- **有界源码文件头 SPDX 与版权合规引擎。** 覆盖 16 类源码扩展名、19 类噪声目录过滤；单文件仅读前 `4,096 B` / 60 行，全局上限 `5,000` 文件 / `20 MiB` 并保留可观测截断诊断；复用递归下降 SPDX 解析器，单文件多声明冲突以不可豁免的 `SOURCE_HEADER_CONFLICT` 阻断，并对照项目根许可输出 `SOURCE_HEADER_ROOT_CONFLICT` 与 `SOURCE_HEADER_UNKNOWN`；缺失文件头仅记覆盖率不默认阻断。
- **离线 Dockerfile 与 Docker Compose 静态合规引擎。** 内置版本化规则库 `application/rules/container-compliance-rules.yaml`（`2026.12.22-container.1`，13 组官方基础镜像家族与 13 项高关注系统包提醒）；支持多阶段 `Dockerfile`/`Containerfile`（`ARG` 展开、内部阶段引用、静态 `RUN` 系统包提取）及安全有界缩进 YAML Compose 解析（拒绝锚点/别名/合并键/非标标签），不拉取远端镜像层。
- **原生容器 SBOM、策略规则、SARIF 与工作台。** 新增 3 个账号隔离只读接口（`/source-headers`、`/container-compliance`、`/rules/container-compliance`）；纯软件与 AI 项目 SBOM 保持原字节不变，含容器项目原生导出 CycloneDX 1.5 `type: "container"` 与 SPDX 2.3 `primaryPackagePurpose: "CONTAINER"` 并通过双向回环校验；组织策略新增可选 `source_header_rules` 与 `container_rules`；SARIF 2.1.0 增量注册 8 条相对路径规则；工作台资源清单、规则中心、策略编排与扫描概览同步升级并在 Google Chrome 159（`1440×900` / `320×900`）实测通过。

## v3.4.0 历史里程碑

OpenGuard v3.4.0 的工程提交（含全站 Forest-Sage 审阅工作台设计系统统一重构）已通过官方 CI。八份预构建 Web 产物共 1,590,686 B。独立终验状态见版本元数据。 [验证记录](VALIDATION.md)

- **离线识别模型与数据集。** 读取本地卡片、配置清单和静态引用。对 Safetensors 与 GGUF 仅读取最多 256 KiB 的头部。截断或超限留作覆盖缺口，权重和数据文件不会加载执行。
- **用证据核对许可与血缘。** 20 项独立 AI 许可按七维条款与用途分级。多来源声明冲突以不可豁免的 `AI_LICENSE_CONFLICT` 标记。显式 `derived_from` 和 `trained_on` 血缘保留证据定位，对照可能的跨代条款错配 `AI_LINEAGE_LICENSE_MISMATCH`。
- **在工作台核对条款。** 资产来源、冲突、责任动作和血缘可回到实际文件。规则目录支持按已声明、明确否与未声明进行三态试算。既有远端观测单列待核验，离线快照照常从本地材料复核。
- **导出证据并应用策略。** CLI 与 SARIF 增量显示 AI 告警。CycloneDX 1.5 与 SPDX 2.3 的 AI-BOM 保留可追溯资产和血缘，支持原生双向回读。组织策略可按许可与风险标签拦截，未知许可保留核验提示。纯软件输出保持原有契约。

## 核心能力

- **保存治理结论。** 在工作台的「报告归档与导出」选择 Report V2 1.2，可在同一份 HTML 或 JSON 里复核正式 Assessment、依赖证据、许可证兼容矩阵及归档当时的组织决策。系统从该账户的策略库读取激活或指定的策略版本，记录生效和被忽略的豁免，并核对该次 ZIP 的暂存根许可证明。以后撤回豁免、策略换版或豁免到期，按快照 ID 下载的附件仍保持创建时的字节。可信零候选 ZIP 可创建 1.2。证明缺失时返回 HTTP 503，可改选 1.0 或 1.1。已有 1.0、1.1 保持原字节读取。
- **在 CI 中查看扫描发现。** 使用 `openguard.py scan --format sarif` 导出 SARIF 2.1.0。适用的组织豁免标记为 `external/accepted`，底层许可证不兼容仍保留独立告警。洁净项目的 `results` 为空，来源文件、可用的 SHA-256 和根包身份分别见 `artifacts` 和 `invocations[0].properties.root_packages`。路径使用经校验的相对位置，输出过滤宿主绝对路径和敏感文本，省略易变运行时间；豁免业务到期时间随审批记录保留。

- **组织策略编排与可审计豁免治理。** 在风险中心创建或切换 `openguard-policy/1` 策略版本，查看每个依赖的原始许可证判断、命中的组织规则和 Evidence ID。`openguard-policy-evaluation/1` 单独记录组织的治理结论。策略可按许可证与用途配置，也可精确覆盖某一生态、包名和版本。
- **限时豁免。** 工作台从选中的发现回填六项条件：生态、包名、精确版本、规范化声明许可证、规则 ID 和四项用途的快照。可申请、批准、拒绝或撤回豁免，最长有效期为 365 天。各账户的私有 `policy.db` 追加保存策略版本、激活和审批事件。根包声明与许可证正文冲突、不安全归档均不可豁免。
- **离线复用审批结果。** 导出 `openguard-waivers/1` 后，CLI 核对记录和整份文件的 SHA-256，再按适用范围与到期时间匹配。导出文件记录导出时的批准状态。工作台撤回后须重新导出并分发给离线使用者。摘要用于校验完整性，接收方仍需核实清单来源。

- **项目级许可证兼容矩阵引擎（`openguard-license-compatibility/1`）。** 支持 40 种 SPDX 规范标识与 `PROPRIETARY`（支持最长 1000 字符的规范复合表达式），基于确定的规则表给出五态结论（`COMPATIBLE`、`CONDITIONAL`、`REVIEW_REQUIRED`、`INCOMPATIBLE`、`UNKNOWN`）与用途感知规则（`commercial`、`distributed`、`modified`、`network_service`）。采用保守目标解析（`explicit` > 唯一清晰的 `root_package` > 冲突/歧义/未声明保留 `UNKNOWN`）；v2.6.1 加固 Web API 与 CLI 共用根目录许可文件（`LICENSE`/`LICENSE.txt`/`LICENSE.md`/`COPYING`/`COPYING.txt`）只读冲突校验、无目标许可证时对目标无关违规（如商业用途下的 `CC-BY-NC-4.0` 与单组件 `AND` 内部矛盾）输出 `INCOMPATIBLE`、成对 `SPDX AND/OR` 表达式对称规约，以及工作台 `LicenseCompatibilityPanel` 切换试算目标或请求失败时即时清空旧结果。提供只读端点 `GET /api/v1/scans/{scan_id}/license-compatibility`（支持 `?target_license=` 覆盖试算）。
- **无头离线扫描 CLI（`openguard.py scan`）。** 复用生产多生态 ZIP 流水线、B58 依赖证据和 SBOM 解析。根目录的 `LICENSE`、`LICENSE.txt`、`LICENSE.md`、`COPYING` 与 `COPYING.txt` 复用 `material-claims/4` 原文解析器和同族 Copyleft 冲突规则，保守报告 `UNKNOWN`，产生 0 条 `SUPPORT`。支持本地项目目录与 ZIP。目录打包剪除 19 类噪音目录，ZIP 先完成逐成员安全检查，再按同一排除策略发现根。默认最多遍历 4 层父目录、采纳 16 个根，超限返回 `partial` 并附诊断码。`--single-root` 将依赖扫描限制在顶层。目录输入中的符号链接或其他非普通条目仍会产生覆盖缺口。
- **报告与 CI 门禁。** 无头扫描默认输出 Text。指定 `--format json`、`--format markdown` 或 `--format sarif` 可切换格式，JSON 使用 `openguard-cli-scan/3`，同时给出 `license_compatibility`、`policy_evaluation` 和各自的计数，报告不含宿主机绝对路径。`--output <file>` 独占新建，拒绝覆盖现有文件。支持 `--target-license <SPDX|PROPRIETARY>` 指定目标许可证、`--usage commercial,distributed,modified,network_service` 记录用途、`--fail-on conflict,copyleft,partial,incompatible,policy` 选择门禁。`--fail-on policy` 在整体治理结论为 `BLOCKED` 时触发。退出码 `0` 表示通过选定门禁，`1` 表示命中选定门禁，`2` 表示参数、输入或运行环境错误。

- **多生态离线扫描。** 支持 npm、Python、Go、Rust、Java、PHP、.NET 和 C/C++。Go 读取 `go.mod` 与 `go.sum`，Rust 读取 `Cargo.toml` 与 `Cargo.lock` v3/v4，Java 读取 `pom.xml` 与 `gradle.lockfile`。CycloneDX 1.5（JSON/XML）及 SPDX 2.3（JSON/tag-value）按组件声明的身份与版本核对 PURL。动态版本、无法解析的依赖与不能唯一确定的冲突保留为待核查证据。
- **npm 与 Python 根包。** ZIP 扫描读取已采纳目录内的 `package.json` 和 `pyproject.toml`。同名 npm 依赖只在同目录配对清单与锁。Python 优先采用 PEP 621 的 `[project]`，仅在该表缺失时读取 Poetry 的 `[tool.poetry]`。根包版本缺失、声明为动态或无效时跳过 Python 根包，独立保留已有依赖观察。根包进入同一扫描、正式 Assessment 和 v4 研判。
- **Cargo 与 Maven 根包。** 已采纳目录内的 `Cargo.toml` 与 `pom.xml` 可绑定明确的根包坐标、版本和 SPDX 声明。LICENSE/COPYING 按目录配对应用根。两个生态的根包均进入 `material-claims/4` 原文定位，也可验证 Copyleft `SPDX_TEXT_CONFLICT`。缺少发行来源绑定时保持 `UNKNOWN`，对应验收产生 0 条 `SUPPORT`。Go 保留依赖证据，`go.mod` 缺少根包版本时不生成推测版本。
- **依赖与版本证据。** B58 离线观察受支持的清单、锁文件及 SBOM。`GET /api/v1/scans/{scan_id}/dependency-evidence` 和工作台展示依赖来源、文件路径、SHA-256、证据 ID 及版本冲突双方。声明、推断和待补证的版本分别呈现。
- **许可材料与条款定位。** `material-claims/4` 识别受支持的 MIT、Apache-2.0、ISC、BSD-2-Clause 和 BSD-3-Clause 完整文本，保留条款的原始字节区间、行号与摘要。条件 `SUPPORT` 需要明确用途、精确对象版本和完整的发行来源与材料绑定。Python 根包可以绑定并解析 MIT 原文，未建立受支持的发行来源绑定时保持 `UNKNOWN`。Apache-2.0 精确匹配 NOTICE 后仍保留 `4(d) 人工核对，结果为 `UNKNOWN`。
- **Copyleft 全文与冲突。** 支持 MPL-2.0、GPL-2.0、GPL-3.0、LGPL-2.1、LGPL-3.0 和 AGPL-3.0 的已收录标准全文。识别到的原文与单项 SPDX 声明不一致时，关联原文及声明证据并给出 `SPDX_TEXT_CONFLICT`。同一 Copyleft 族的 `-only` 与 `-or-later` 声明不会因识别到该族标准全文而触发冲突。Copyleft 保留源代码披露或文件范围人工复核，规则不产生 `SUPPORT`。
- **增量研判与固定归档。** 补材或回答后生成影响集与新版 Result，历史 Result 可按原 ID 只读复核。Report V2 的三个版次均绑定正式 Assessment 并提供不可变 HTML/JSON。1.1 包含依赖证据，1.2 另含兼容与策略治理审计。评估包保留相关版本与摘要。

## 快速启动

### 原生 macOS / Linux

将 ZIP 解压到新的用户可写目录，进入 `OpenGuard/`。需要 CPython 3.12（含 venv/pip）、Git 和现代浏览器。启动器面向 macOS 和 Linux，Windows 使用 WSL2 的 Linux 用户目录。跨平台实测范围见 [VALIDATION.md](VALIDATION.md)。

```sh
python3.12 verify_package.py
python3.12 openguard.py setup
python3.12 openguard.py check
python3.12 openguard.py self-test
python3.12 openguard.py start
```

`verify_package.py` 核对清单中 1,124 份文件的字节数和 SHA-256。`setup` 默认从 PyPI 安装 [27 项固定依赖](deployment/requirements.lock)。已有匹配平台及 CPython 3.12 的完整 wheelhouse 时，可用 `python3.12 openguard.py setup --offline-wheelhouse /path/to/wheelhouse` 离线安装。wheelhouse 由开发者单独准备。已有满足同一锁文件的 venv 时，可用其解释器运行 `check`、`self-test` 与 `start`。

`self-test` 启动临时回环服务，使用隔离的 `TEST_ONLY` 账户与数据验证 `material-claims/4`、补材引起的 r1→r2 变化、历史 Result 的原字节和评估包下载。本版已复验 37 项自检。自检证据保存在该包的 `runtime/self-tests/`，服务在命令退出前停止。

也可使用 `sh ./start.sh`，或在 macOS 运行 `./启动OpenGuard.command`。打开终端显示的 `READY http://127.0.0.1:端口/`，在本包中注册本机账号。用 `--port` 指定空闲端口，按 Ctrl+C 停止服务。预构建页面位于 `web/`，普通运行无需 Node 或 Vite。账号、扫描和报告写入当前包私有的 `runtime/`。

### Docker Compose

在解压后的 `OpenGuard/` 目录运行 `docker compose up --build`，通过 `http://127.0.0.1:8000/` 访问。Compose 仅在宿主机回环地址发布端口。容器以专用非 root 用户运行，账号、扫描和报告保存在 `openguard_runtime` 命名卷，Python 依赖位于镜像内的 `/opt/openguard-venv`。`docker compose stop` 停止服务并保留数据卷。首次构建需要镜像仓库、系统软件源和 Python 包索引。

例如，运行 `OPENGUARD_HOST_PORT=18000 docker compose up --build` 后，通过 `http://127.0.0.1:18000/` 访问。Compose 会将同一端口传给容器内的 `OPENGUARD_PUBLIC_PORT`。网关同时接受内部端口和显式声明的映射端口上的 `127.0.0.1` 与 `localhost`。

需要在容器内使用宿主机 Ollama 时，启用 `OPENGUARD_CONTAINER_MODE=1` 与 `OPENGUARD_OLLAMA_DOCKER_HOST=1` 两个开关，再显式选择固定主机端点。Compose 在容器内设置第一个开关。宿主机的 Ollama 必须能够从 Docker 主机网关访问。

```sh
OPENGUARD_OLLAMA_DOCKER_HOST=1 \
OPENGUARD_MODEL_ORIGIN=http://host.docker.internal:11434 \
docker compose up --build
```

使用容器模式与上述明示端点时，Assistant 和 P2 AI 仍由用户发起。直接在宿主机运行 `start.sh` 时，服务监听和模型连接分别限定为 `127.0.0.1` 和 `http://127.0.0.1:11434`。

### 无头扫描 CLI（本机与 Docker）

使用满足锁文件的 CPython 3.12 环境运行。当前解释器缺少锁定依赖时，CLI 可只读复用已安装且通过校验的包内 `runtime/venv`，在同一 PID 内至多调用一次 `execve`，并使用 `-B` 禁止写入字节码。扫描阶段禁止网络和子进程，模型调用为 0，且不创建或写入包内 `runtime/`。

```sh
python3.12 -B openguard.py scan samples/is-number-7.0.0-derived.zip --format json
python3.12 -B openguard.py scan samples/is-number-7.0.0-derived.zip --format sarif --output findings.sarif
python3.12 -B openguard.py scan ./my-project --format markdown \
  --target-license Apache-2.0 \
  --usage commercial,distributed,modified,network_service \
  --fail-on conflict,copyleft,partial,incompatible
```

创建治理归档时，打开已完成扫描的正式评估，在「报告归档与导出」选择 1.2，核对策略、用途与目标许可证后保存。可用相同报告链接重新查看并下载 HTML、JSON。

若要在命令行应用组织策略，用 `--policy` 指定策略 JSON，用 `--waivers` 指定从工作台导出的豁免原件。例如：

```sh
python3.12 -B openguard.py scan ./my-project --usage commercial,distributed \
  --policy ./policy.json --waivers ./waivers.json --fail-on policy --format json
```

JSON、Text、Markdown 使用同一份治理判定。JSON 保留豁免理由中的原始换行及绑定摘要；Markdown 表格和 Text 审计行会把每个 CR、LF 各显示为一个空格。使用者可同时查看原始许可证规则、实际命中的治理规则和证据 ID。

镜像已构建时，可在无网络容器中扫描内置 ZIP。将 `openguard:local` 替换为本地镜像名。

```sh
docker run --rm --network none --security-opt no-new-privileges openguard:local \
  /opt/openguard-venv/bin/python -B openguard.py scan samples/is-number-7.0.0-derived.zip --format json
```

### 分发校验、整改清单与提交门禁

```sh
python3.12 -B openguard.py bundle ./my-project --output materials.zip
python3.12 -B openguard.py verify-bundle materials.zip --strict --format json
python3.12 -B openguard.py portfolio ./api ./web-client --export-tasks tasks.csv
python3.12 -B openguard.py portfolio ./api --waivers waivers.json --expiring-within 30
python3.12 -B openguard.py diff-gate ./my-project --base HEAD~1 --head HEAD \
  --usage distributed --fail-on blocked,conflict,incompatible,policy --pr-comment review.md
```

`verify-bundle` 仅需标准库，离线核对归档安全、九份材料、摘要、扫描身份、上游原文待补清单和双 SBOM / SARIF。普通模式验证包内一致性，`--strict` 还会拦截阻断风险与待补原文。确认发布者身份时请向独立渠道核对整包 SHA-256。退出码 0 为通过，1 为材料或门禁未通过，2 为输入输出或参数错误。文件输出均要求新路径。

`diff-gate` 只读解析本地已有的两份提交，默认用 `blocked` 阻断。也可用 `--changed-files paths.txt` 查看当前目录与逐行相对路径关联的发现。该模式仅提供当前范围，历史增减需要两个提交。Action 默认使用 `full`，`mode: diff-gate` 需要 `diff-base` 和 `diff-head`，`pr-comment-path` 指定评审摘要新文件，详见 [工作流示例](deployment/examples/openguard-pr-gate.yml)。

项目组合按同一账号的项目标识归并。上传 ZIP 使用同名快照，历史扫描在当前策略口径下比较。整改导出支持 `.json`、`.md` 和 `.csv`，也可用 `--tasks-format` 显式指定格式。到期雷达使用 UTC 时点，CLI 仅读取所提供的豁免导出文件。

### 从扫描到报告

1. 上传待审查项目的 ZIP。可用 `samples/is-number-7.0.0-derived.zip` 熟悉流程，并声明商业使用、分发或修改等实际用途。
2. 核对资源、依赖证据和 v4 概览。将 `samples/is-number-LICENSE.txt` 的原字节复制为 `LICENSE.txt` 后补充，关联准确对象、版本和来源，再查看 r1 至 r2 的影响集。
3. 保存正式 Assessment 和报告快照，再下载 HTML 或 JSON。交接材料和版本依据时，可导出当前 Result 的完整评估包。

`samples/http-server.bundle` 是固定本地 Git 样例。启动器核对其摘要，并使用该固定离线来源。样例和第三方归属见 [RESOURCE_USAGE.md](RESOURCE_USAGE.md)。

## OpenGuard-Bench v2 五生态评测

开发者可以用锁定的 CPython 3.12 环境，从包根目录运行下列命令。为两次运行各指定一个包外空目录，示例在包的同级目录保存结果。

```sh
python3.12 -B application/benchmarks/run_bench_v2.py --output-dir ../bench-v2-results
python3.12 -B application/benchmarks/ablation_v4.py --mode deterministic-stub --output-dir ../ablation-stub-results
```

冻结 Bench-v2 原协议实测主例 39/40、断言 184/185、校准 1/1、严重安全错误 0。唯一差异 `gov_unstaged_archive` 因可信零候选返回 200，旧金标为 503。同一输入删除证明后恢复 503 的对照单列。

基准清单包含 41 例。主集覆盖 npm、PyPI、Go、Rust、Java 与治理场景，按家族划分为 25 个开发病例与 15 个留出病例，另有 `is-number@7.0.0` 历史对照。运行器先用冻结的 JSON Schema 校验清单及材料身份，再在隔离数据中扫描、归档并导出结果。[清单契约](application/schemas/bench/v2/manifest.schema.json) · [数据集](application/benchmarks/bench_v2/manifest.json)

消融脚本在 `application/benchmarks/` 内运行。A0 使用规则，A1 使用自由提示，A2 只允许模型选择与当前资源绑定的候选引文和行动。实验使用临时扫描和评估记录，用户的 ScanRun 与 Assessment 不参与写入。`--mode deterministic-stub` 可离线检查协议和回退。显式选择 `--mode live-ollama` 时，脚本核对本机回环端点、Ollama 版本与模型摘要。

TASK69B 在 22 个 AI 暂拟标签的开发病例上完成真机对照。A2 首次采纳 19 个 npm/PyPI 病例，另 3 个 Go/Rust/Java 病例回退到 A0，A2 在这三例调用模型 0 次。A1 的 22 份自由输出全部无法评分。该结果适用于这批开发病例。人工双盲复核、留出集真机消融与跨设备复测仍待完成。日常扫描与本版冷验调用模型 0 次，模型权重由使用者另行准备。[实测口径](VALIDATION.md)

TASK74B 使用同一固定本机模型（Ollama `0.33.3` 与 `qwen3:4b-instruct-2507-q4_K_M`），在 npm、PyPI、Go、Cargo、Maven 五生态的 22 个开发病例上完成 44 次真实生成。A2 22/22 首轮采纳，严重安全错误、伪引、非法动作、必需动作漏选和回退均为 0。A1 的 22 份输出不可评分。该结果限于 AI 暂标开发集，本版冻结与冷验的实时模型调用为 0。包外原件见 `output/releases/v2.10-task74b/`。

## 可选本地模型

扫描、材料提交、版本复核和报告导出均可独立运行。已自行配置 Ollama `0.33.3` 与 `qwen3:4b-instruct-2507-q4_K_M` 时，可用 `python3.12 openguard.py model-check` 核对本机模型身份。包内未附模型权重或模型服务。

用户可以明确选择同一扫描的一项 npm、PyPI、Go、Cargo 或 Maven 资源，发起 `openguard-action-plan/3` 研判。程序从该资源的 `material-claims/4`、已选绑定材料和 B58 版本证据生成候选目录。模型只能选择目录中的引文及行动码，中文核验行动由程序按固定模板渲染。结果单独保存，模型失败、超时或越权时，正式规则结论保持原样。未选择资源的旧请求沿用 `action-plan/2` 路径。

应用默认关闭 `OPENGUARD_P2_AI_V4_PLAN`，包内本地 `TEST_ONLY` 启动器显式提供该能力。关闭时新协议请求会被拒绝。本版冷验使用确定性替身验证协议。TASK69B 历史对照与 TASK74B 的五生态包外真机结果见上文。

## 使用边界与路线图

依赖发现、材料完整性、文本支持、条款适用和实际履约分别呈现。`UNKNOWN` 表示当前证据或规则不足，带条件的 `SUPPORT` 仍需按实际分发范围核对。历史归档用于复核当时证据，更新用途或材料后应审查新版结果。

- **v2.7.0** 已交付账户内的组织策略编排与可审计豁免审批流。
- **v2.8.0** 已实现 Report V2 1.2 不可变治理归档与离线 SARIF 2.1.0 导出。
- **v2.9.0** 已交付 OpenGuard-Bench v2 五生态离线评测底座与本地 Qwen3 4B 的 A0/A1/A2 真机消融实测。
- **v2.10.0** 已发布并经 PR #8 收编至受保护主分支。涵盖 SPDX 递归下降解析、`2026.12.1` 的 40 条义务规则、TASK73B 七项修复、Monorepo 有界多根与 `--single-root`、五生态受控 v4，以及 TASK74B 真机复消融。
- **v3.0.0** 已公开发布并经 PR #10 收编至受保护主分支。保留基线增量门禁、标准 SBOM、Action 和可信零候选归档。
- **v3.1.0** 完成工作台、导航和 DevOps 改进，已公开发布并经 PR #11 收编至受保护主分支。
- **v3.2.0** 已公开发版并完成受保护主分支收编，引入多根证据投影、在线 SARIF、策略审计和归档索引。
- **v3.3.0** 扩展锁文件扫描、单根切换、大仓检索和工作台表达。已完成公开发布和主干收编。
- **v3.4.0** 接入 AI 资产离线核验、规则试算、血缘对照和 AI-BOM。已发布并经 PR #15 合入主干。
- **v3.5.0** 新增源码头与容器清单合规核验，已发布并经 PR #16 合入主干。
- **v3.6.0** 新增分发包、项目组合治理并更新构建与测试锁，已发布并经 PR #17 合入主干。
- **v3.7.0** 离线核验九成员分发包，按扫描时间查看项目变化和豁免到期情况，导出整改工单。Git 变更门禁只读比较两个本地提交，支持生成 PR 评审摘要。已完成本地冻结。
- **v3.8.0** 扩展 uv、Poetry、Pipenv、Composer、NuGet 和 vcpkg 的离线解析。工作台可按来源和包生态筛选，并把同一项目根的版本冲突带入组合趋势、整改清单、SARIF、分发包和提交门禁。当前为本地冻结候选。

OpenGuard 自有代码采用 [Apache-2.0](LICENSE)。第三方组件按各自许可归属，见 [RESOURCE_USAGE.md](RESOURCE_USAGE.md)。
