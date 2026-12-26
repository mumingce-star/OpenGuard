# OpenGuard v3.8.0 验证记录

工程提交 `285ffb0bd756ff9c9b4bd1300132cd44ce16f17f` 已完成 GitHub OpenGuard CI [Run 51949628717](https://github.com/mumingce-star/OpenGuard/actions/runs/51949628717)，第 1 轮有效结果 4/4。工程分支 `feat/v3.8-modern-ecosystems`，工作流对象 `b897e2948ff5c92873d502f774b9b9020751392c`。前后端按独立选择器运行，重复选中的专项只单列结果。

## 版本能力与工程验收

扩展 uv、Poetry、Pipenv、Composer、NuGet 和 vcpkg 的离线解析。工作台可按来源和包生态筛选，并把同一项目根的版本冲突带入组合趋势、整改清单、SARIF、分发包和提交门禁。

离线混合仓实扫 12 种来源格式、347 个组件，其中依赖 340 个。包含截断的锁文件和未锁定的版本，状态为 partial。实测 2 项版本冲突，选择 MIT 分发目标时有 1 项不兼容。双 SBOM 分别回读 348 / 347 个节点与 13 / 13 条边，坐标差异及禁止缺口均为零。材料包九项成员完整，严格模式按冲突阻断。详情见 `output/releases/v3.8-task103-backend/logs/large-repo.json`。

- 核心 Python 1087/1087，持久化 ZIP 45/45（调度 44、平台 1），Notice 163/163，真实回环自检 37/37。
- 保留 Bench-v2 原考卷与金标，主例 39/40、断言 184/185、校准 1/1，严重错误 0。可信零候选证明存在时返回 200，删除证明后在隔离对照中返回 503。确定性替身 A2 22/22 适格。真实模型调用 0。
- 前端 tsc 与 package 206、v31 15、v32 17、v33 12、v33b 6、v34 26、v35 24、v36 18、v37 15、v38 16、v38-sealed 16、workflow 195。本轮配置 39/39。Google Chrome 159.0.8154.113 导航 9/9，真实工作台 22 个视图均无横向溢出，两个视口实盘下载 6 件。浏览器外部 TCP 与成功 UDP 连接均为 0。
- 冻结包 1,125 成员，清单预期 1,124/1,124，八件 Web 共 1,691,534 B。冷验从冻结对象重建并解压执行，最终实测与 SHA-256 登记在 `output/releases/v3.8.0/TASK104_RECEIPT.md`。

## v3.7.0 历史验证记录

工程提交 `cac7f8d0fdc3fbe1e30bd6d911611c8d5367fc85` 已完成 GitHub OpenGuard CI [Run 51944275328](https://github.com/mumingce-star/OpenGuard/actions/runs/51944275328)，第 1 轮有效结果 4/4。工程分支 `feat/v3.7-verify-trends-diffgate`，工作流对象 `d0b3dae0ea7981a5709ad3f4de325cc41f167058`。前后端按独立选择器运行，重复选中的专项只单列结果。

## 版本能力与工程验收

离线核验九成员分发包，按扫描时间查看项目变化和豁免到期情况，导出整改工单。Git 变更门禁只读比较两个本地提交，支持生成 PR 评审摘要。

- 核心 Python 1018/1018，持久化 ZIP 45/45（调度 44、平台 1），Notice 163/163，真实回环自检 37/37。
- 保留 Bench-v2 原考卷与金标，主例 39/40、断言 184/185、校准 1/1，严重错误 0。可信零候选证明存在时返回 200，删除证明后在隔离对照中返回 503。确定性替身 A2 22/22 适格。真实模型调用 0。
- 前端 tsc 与 package 206、v31 15、v32 17、v33 12、v33b 6、v34 26、v35 24、v36 18、v37 15、v37-sealed 15、workflow 195。本轮配置 38/38。Google Chrome 159.0.8154.113 导航 9/9，真实工作台 16 个视图均无横向溢出，两个视口实盘下载 6 件。浏览器外部 TCP 与成功 UDP 连接均为 0。
- 冻结包 1,122 成员，清单预期 1,121/1,121，八件 Web 共 1,677,908 B。冷验从冻结对象重建并解压执行，最终实测与 SHA-256 登记在 `output/releases/v3.7.0/TASK102_RECEIPT.md`。

## v3.6.0 历史验证记录

工程提交 `d6f46b8346718d5b3a2d02a2270eaa8a2ca431f6`，分支 `feat/v3.6-bundle-and-portfolio`。官方 OpenGuard CI Run `51802781321` 与该提交的 push 绑定（Attempt 1 中 Ubuntu / 前端 / Docker 首轮 3/4 通过，`macos-latest` Job `160149618036` 在未分配宿主节点 `runner_id=0/steps=0` 时因托管池容量取消；单次 `rerun-failed-jobs` Attempt 2 后 **4/4 success**），四份原始作业日志精确 checkout 该提交且错误标记均为 0。 [官方运行](https://github.com/mumingce-star/OpenGuard/actions/runs/51802781321)

- Ubuntu（Job `160157219260`）与 macOS（Job `160157217808`）各通过核心 Python 975/975（原 970 项 + TASK98 5 项）、41 例 Bench 清单、SARIF 冒烟、离线 `openguard.py bundle`（9 成员 / 8 项自检）与 `openguard.py portfolio` CLI 冒烟及 37/37 隔离自检。
- 前端（Job `160157276631`）使用 `pnpm install --frozen-lockfile`（`vite@8.4.6`、`source-map-js@1.3.0`），生成 TASK37 5、TASK78 1、TASK79 1、TASK86 13、TASK89 31、TASK92 44、TASK95 11、TASK98 5 项工作台取证；v36 live 18/18 与当轮 TASK98 producer SHA-256 绑定，配置 37/37，导航 9/9（16 项入口），TypeScript 与 Vite 8.4.6 生产构建通过。
- Docker（Job `160157261121`）使用锁定 `pytest==9.0.3` 的 `deployment/requirements.lock` 构建，以 UID 10001 在 `--network none` 下通过自检 37/37、只读 SARIF 冒烟、映射接口 200/200/403 与正常退出 0。

## 已签收前后端与红队审计证据

- **TASK98 后端** `3f3c6e0c9d9eb3ee0268a27691647b7fe8a95760`（R2 独立红队验收 `PASS`，闭环全部 9 项发现），证据 7/7（清单 SHA-256 `9e2a46d683c3c3d6bc46edce3db8811d727784ab5f559d7fd9743c12fef127fd`）；`pytest 9.0.3` 隔离环境下核心 Python 975/975、ZIP 44/44、Notice 444/444（当时扩大选集）、自检 37/37、Bench-v2 39/40（断言 184/185、严重错 0）、确定性替身 A2 22/22；真实 ASGI 抓包 10 项。
- **FRONTEND_V3.6 前端** `de04857cb4ef74ce1aa8706adac2dfb54eecbd23`（R2 独立红队验收 `PASS`，闭环全部 7 项发现含空账号 `policy_pass_rate: null`、`WAIVED` 策略、组合导出必选 `Content-Digest` 与原型链安全），证据 17/17（清单 SHA-256 `444486322f1989c51c4457988bcef454cbe057e1c0aecbfab829b100f8951353`）；v36 sealed/live 各 18/18，Google Chrome `159.0.8154.113` 原生沙箱下导航 9/9、桌面 1440×900 与窄屏 320×900 双视口 10/10 全视图（10 张截图，含空账号与真实 ZIP/JSON/Markdown 下载验证）零溢出、搜索框左内边距 42px、零外网请求。
- **Dependabot 安全升级与保护文件边界**：`pytest 9.0.3`、`vite 8.4.6`、`source-map-js 1.3.0`，零新增运行时依赖；规范 61 项受保护清单中除上述 2 份授权锁文件外，其余 `59/59` 核心保护文件 SHA-256 逐字节一致。

持久化 ZIP（durable ZIP）按调度测试 44 项与跨平台能力测试 1 项合计 45/45。历史 44/44 仅指调度测试。各独立套件分母分别报告。

## v3.6.0 冻结包洁净冷验

本节列出双构与第三次独立重打包 ZIP 解压后的冷验口径，终版实测结果、摘要与红队签收见 `output/releases/v3.6.0/TASK99_RECEIPT.md`。

| 门禁 | 核验口径 |
| --- | --- |
| 包完整性与冻结文档 | 1,112 个成员，清单 1,111/1,111，Web 8/8 合计 1,503,502 B，工作流对象 `1504336079155f6767947cf5dbd35af526899a28` |
| Python 全门禁与自检 | 核心 Python 975（970+5）、ZIP 派发 44、Notice 163、隔离自检 37。分母独立记录。 |
| 冻结基准与确定性替身 | Bench-v2 主病例 39/40、断言 184/185、校准 1/1、严重错误 0；有证明 200，移除证明 503；五生态 A2 22/22 适格。 |
| 前端与 Web 重建 | tsc、206/206、v31 15/15、v33 live 12/12、v33b 6/6、v35 sealed 24/24、v36 sealed/live 18/18、配置 37/37、Chrome 159.0.8154.113 导航 9/9；生产构建 Web 8/8 逐字节一致。 |
| 离线 CLI 与分发包/组合 | `openguard.py check`、四格式离线 CLI、SARIF 3.6.0、`openguard.py bundle`（9 成员 / `BUNDLE_SHA256SUMS` 8/8 自检 / `--fail-on-blocked`）、`openguard.py portfolio`（JSON/Markdown/SARIF）。 |

## v3.5.0 历史验证记录

工程提交 `74ddec02c3ace6bfa2a599db7b7bc8612d7238c5`，分支 `feat/v3.5-source-container-compliance`。官方 OpenGuard CI Run `51732608466` 与该提交的 push 绑定，首轮 4/4，重跑 0 次，四份原始作业日志精确 checkout 该提交且错误标记为 0。 [官方运行](https://github.com/mumingce-star/OpenGuard/actions/runs/51732608466)

- Ubuntu 与 macOS 各通过核心 Python 970/970（原 959 项 + TASK95 11 项）、41 例 Bench 清单与 SARIF 冒烟及 37/37 自检。
- 前端生成 TASK37 5、TASK78 1、TASK79 1、TASK86 13、TASK89 31、TASK92 44、TASK95 11 项工作台取证；v35 live 24/24 与当轮 TASK95 producer SHA-256 绑定，配置 36/36，导航 9/9，TypeScript 与 Vite 生产构建通过。
- Docker 以 UID 10001 测试，`--network none` 下自检 37/37，只读 SARIF 冒烟、映射接口 200/200/403 与正常退出 0 全部通过。

## 已签收前后端与安全审计证据

- TASK95 后端 `fba4f46f28dd452e5d7aea9fbafed94411d50ac0`，独立红队验收 `PASS`，证据 15/15；核心 Python 959/959 + TASK95 11/11 + ZIP 44/44 + Notice 163/163 + 零候选 33/33 + 自检 37/37；真实 ASGI 抓包 16 项。
- FRONTEND_V3.5 `f85db21df507cd92c6ebd51eb9b288d3c8103e65`（R2 独立红队验收 `PASS`，闭环 B1/M1/M2），证据 18/18；v35 sealed/live 各 24/24（含容器规则正文规范 JSON SHA-256 校验与 3/3 坏摘要拒绝），Google Chrome `159.0.8154.113` 原生沙箱下导航 9/9、桌面 1440×900 与窄屏 320×900 双视口 10/10 全视图（10 张截图）零溢出、零报错、搜索框左内边距 40px、零外网请求。
- Dependabot 只读审计（`output/releases/v3.5-task96-ci/DEPENDABOT_AUDIT_REPORT.md`）：默认分支 9 条开放告警（`1 Critical / 2 High / 5 Medium / 1 Low`）全部属于构建/开发/测试期依赖，生产运行时可达为 `0`；两份受保护锁文件零改动，61/61 保护文件完好。

## v3.5.0 冻结包洁净冷验

本节列出双构与第三次独立重打包 ZIP 解压后的冷验口径，终版实测结果、摘要与红队签收见 `output/releases/v3.5.0/TASK96_RECEIPT.md`。

| 门禁 | 核验口径 |
| --- | --- |
| 包完整性与冻结文档 | 1,103 个成员，清单 1,102/1,102，Web 8/8 合计 1,644,178 B，独立容器规则与 AI 规则摘要一致 |
| Python 全门禁与自检 | 核心 Python 970（959+11）、ZIP 派发 44、Notice 163、零候选与 Action 33、隔离自检 37。分母独立记录。 |
| 冻结基准与确定性替身 | Bench-v2 主病例 39/40、断言 184/185、校准 1/1、严重错误 0；有证明 200，移除证明 503；五生态 A2 22/22 适格。 |
| 前端与 Web 重建 | tsc、206/206、workflow 195/195、v31 15/15、v32 17/17、v33 12/12、v33b 6/6、v34 live 26/26、v35 live/sealed 24/24、配置 36/36、Chrome 159.0.8154.113 导航 9/9；生产构建 Web 8/8 逐字节一致。 |
| 离线 CLI 与容器 SBOM | `openguard.py check`、四格式离线 CLI、SARIF 3.5.0、源码头冲突退出码 1、原生容器 CycloneDX 1.5 / SPDX 2.3 双向回读与纯软件零污染。 |

## v3.4.0 历史验证记录

工程提交 `10fb2d51dbccf9c78510bdd10e73acd777d43759`（基于 `63f7e0f654d3257f16157e6be8492d2eb149ad34` 完成全站设计系统统一与离线 Web 重建），分支 `feat/v3.4-ai-asset-compliance`。官方 OpenGuard CI Run `48056524196` 与该提交的 push 绑定，首轮 4/4，重跑 0 次（前置 UI 改造前基线为 Run `48016324504` 首轮 4/4）。 [官方运行](https://github.com/mumingce-star/OpenGuard/actions/runs/48056524196)

- Ubuntu 与 macOS 各通过核心 Python 959/959、41 例 Bench 清单与 SARIF 冒烟及 37/37 自检。959 项包含原 915 项与 TASK92 44 项。
- 前端生成 TASK37 5、TASK78 1、TASK79 1、TASK86 13、TASK89 31、TASK92 44 项工作台取证。v34 live 26/26 与该轮 TASK92 producer SHA-256 绑定，配置 35/35，导航 9/9，TypeScript 与 Vite 通过。
- Docker 以 UID 10001 测试，`--network none` 下自检 37/37，映射接口核对 200、200、403 和正常退出 0。

## 已签收前后端证据

- TASK92 `63efa363991ef5586422495b43953d6314341087`，证据 64/64，原选择器 915/915 加新专项 44/44，真实 ASGI 15/15。双 AI-BOM 原生回读与原软件双格式字节一致性通过。
- FRONTEND_V3.4 `179a9f41c8ebea36a3494e9dea6d3b3038418ed5`，证据 57/57。v34 sealed/live 各 26/26，Chrome 158 全链路 11/11、独立导航 9/9、21 张截图、320px，外部 TCP 端点为 0。

- UI_POLISH `10fb2d51dbccf9c78510bdd10e73acd777d43759`：TASK93D 在 `Google Chrome 159.0.8154.110` 隔离真实后端上复验导航 9/9。桌面 1440×900 与窄屏 320×900 共留档 20 张新截图。页面溢出、禁用文案、报错、外部 TCP 与 UDP 载荷均为 0，搜索框内边距实测 40px。
- TASK93C Stage 1 审计 `output/releases/v3.4-task93c-ci-audit/` 已独立终验。证据 13/13，Run `48056524196` 首轮 4/4，四份原始日志错误标记均为 0。本轮直接离线复用该审计包。

## v3.4.0 冻结包洁净冷验

本节列出双构 ZIP 解压后的五项冷验口径。终版实测结果与日志见包外回执。

| 门禁 | 核验口径 |
| --- | --- |
| 包完整性与冻结文档 | 1,087 个成员，清单 1,086/1,086，Web 8/8 合计 1,590,686 B，独立 AI 规则摘要一致 |
| Python 全门禁与自检 | 核心 Python 959、ZIP 派发 44、Notice 163 与隔离自检 37。分母独立记录。 |
| 冻结基准与替身（`TASK93` 同树基线留档） | 主病例 39/40、断言 184/185、校准 1/1、严重错误 0。有证明 200，移除证明 503，五生态 A2 22/22 适格；ZIP 44/44、Notice 163/163 |
| 前端与 Web 重建 | tsc、206/206、v31 15/15、v32 17/17、v33 12/12、v33b 6/6、v34 live 26/26、workflow 195/195、配置 35/35、Chrome 159.0.8154.110 导航 9/9。生产 Vite 重建 Web 8/8。 |
| 离线 CLI | `openguard.py check`、JSON、SARIF 3.4.0、CycloneDX 1.5、SPDX 2.3、AI 冲突退出码及双 AI-BOM 原生回读。 |

冻结 Bench 原金标 `gov_unstaged_archive` 留存预期 503（可信零候选对照有证明 200、移除证明 503）。各套件分母独立。隔离复验外网与实时模型生成均为 0。终版记录位于 `output/releases/v3.4.0/TASK93D_RECEIPT.md`，UI 重构前基线留档于 `output/releases/v3.4.0-pre-ui-polish/`，旧候补 b1f8797 留档于 `output/releases/v3.4.0-b1f8797-superseded/`。

## v3.3.0 历史验证记录

工程提交为 `20a7c85c9162ea02d0b6434e81fdd7138c960e3c`，分支 `feat/v3.3-lockfiles-and-dogfooding`。OpenGuard CI Run `47815968240` 与该 push 绑定，首轮 4/4，重跑 0 次，原作业日志错误标记 0。 [官方运行](https://github.com/mumingce-star/OpenGuard/actions/runs/47815968240)

- Ubuntu 和 macOS 分别通过核心 Python 915/915、41 例 Bench 清单、SARIF 冒烟和 37/37 自检。915 项由原 860 项、TASK89 31 项和 TASK89B 24 项组成。
- 前端实测生成 TASK37 5、TASK78 1、TASK79 1、TASK86 13 和 TASK89 31 项取证。v33 12/12 使用同一 Run 生产步骤的 SHA-256，v33b 6/6。配置 34/34、导航 9/9、TypeScript 与 Vite 通过。
- Docker 以 UID 10001 运行，在 `--network none` 下完成 37/37 自检，映射接口成功步骤核对 200、200、403 和正常退出 0。

## TASK90 硬停与 TASK90B 修复

- TASK90 官方 Run `47809324078` 首轮为 3/4。Ubuntu 核心门禁 913 通过、2 项失败，均在读到已持久化终态后立即检查临时 ZIP。该轮归档为 `output/releases/v3.3-task90-ci/`，清单 52/52，独立复核 `HARD_STOP_COMPLIANT`。
- TASK90B 在测试里等待 dispatcher 工作线程结束，再检查 ZIP、ready 记录和诊断。80 毫秒延迟在旧测试复现两处失败。修复后无延迟与注入延迟两轮分别通过 24/24。官方首轮 4/4 绑定工程提交 `20a7c85c9162ea02d0b6434e81fdd7138c960e3c`。业务、工作流和 Web 产物保持原字节。

## 已签收的工程与前端证据

- TASK89 `f342fc57b1160522798a527058203b8ece825e19`，证据 53/53，原 Python 860/860、专项 31/31。六原件自扫为 pnpm 86 项、Python 锁 27 项。大仓 333 条依赖证据，上传及扫描实测 2.829 s。
- FRONTEND_V3.3 `b22b007b535a610540f45e4f70e749d3d37a8647`，证据 73/73。Chrome 158 两轮各 11/11，封存 37 张截图，覆盖 320px。双 SBOM 读回为 CycloneDX 338/92 和 SPDX 337/92。
- TASK89B `4f4132276dcb45248796e1b83fb643bfc2403ba3`，证据 70/70，AST 与动态专项 24/24。封存全栈风格手册、真 ASGI 捕获、旧报告和 P2 历史只读回放证据。
- FRONTEND_V3.3B `79ceac28edf5cd6910aa2cb8a6487fca3d028789`，证据 58/58。19 项禁用词清零，搜索框图标到输入起点间隙实测 12px，v33b 6/6，Chrome 158 业务验收 21/21。

## 五项洁净冷验

以下为同一工程提交的冻结草稿洁净冷验实测。终版 ZIP 从冻结提交重建并复验，摘要和终版日志见包外回执。

| 分组 | 核验结果 |
| --- | --- |
| 包和冻结文档 | ZIP 1,071 件，清单 1,070/1,070，Web 8 件及 1,453,958 B 核对一致 |
| Python 与宿主自检 | 915/915、持久化 ZIP 44/44、Notice 163/163、自检 37/37 |
| 基准与确定性替身 | Bench-v2 39/40、184/185、校准 1/1，严重安全错 0。证明存在 200，移除证明 503。stub 22/22 |
| 前端兼容 | tsc、206/206、v31 15/15、v32 17/17、v33 live 12/12、v33b 6/6、workflow 195/195、导航 9/9、配置 34/34。Vite 重建 8 件逐字节一致 |
| 离线命令行 | check、JSON、SARIF 2.1.0、CycloneDX 1.5、SPDX 2.3。SARIF semanticVersion 为 3.3.0。真实六原件 ZIP 默认多根读取 86/27，单根复现顶层缺清单，另用已有顶层清单的样例验证单根成功 |

Notice 历史夹具验摘要后只放入隔离测试副本。各套件分母独立。冷验外网与真实模型调用均为 0。终版冻结提交、双构摘要和日志见 `output/releases/v3.3.0/TASK90B_RECEIPT.md`。

## v3.2.0 及前序历史记录

以下为既往版本的归档记录，保留原验证分母与当时状态。

工程 SHA 为 `1a7d01960bb0510c2c708169b82912efa4a570b9`，分支 `feat/v3.2-workbench-elevation`。OpenGuard CI Run `47662138630` 为该 SHA 的 push 首轮 4/4，重跑 0 次。 [官方运行](https://github.com/mumingce-star/OpenGuard/actions/runs/47662138630)

- Ubuntu 与 macOS 各 860/860 Python、41 例 Bench 清单、SARIF 离线冒烟和 37/37 自检。完整基准跑分按下方本地冷验记录。
- 前端生成 TASK37 5、TASK78 1、TASK79 1、TASK86 13 份测试结果。v3.2 17/17 绑定同一 Run 生产步骤的 ASGI 捕获摘要。导航 9/9，配置 33/33，TypeScript 与 Vite 通过。
- Docker 使用非 root UID 10001 并通过 `--network none` 检查与自检。映射接口成功步骤核对 200、200、403 和正常退出 0。

## 已签收的前后端实证

- TASK86 `d9ec115aaaa7b7106e00c4984f08c3f43aee1032`，42/42 证据。历史原选择器 847/847、专项 13/13，本单合并选择器 860/860。
- FRONTEND_V3.2 `4839c8adc0aa42516e1a002bdd0d8415e73b6b2e`，63/63 证据。真实 Chrome 158 行为 12/12、38 张截图、320px 移动视口。SARIF 新增、未变、缺席为 5/1/5，双 SBOM 各为 5 节点、4 边、0 禁止缺口，PDF 7 页，外部 TCP 端点为 0。
- 本轮导航在 Chrome 原生沙箱与回环约束下独立计 9/9。本轮模型生成 0 次。

## 五项洁净冷验

以下数值来自冻结草稿五项洁净冷验。完整终版记录及稿件复验系于包外回执。

| 冷验 | 实测口径 |
| --- | --- |
| 完整性与文档 | 1,053 个 ZIP 成员，`verify_package.py` 1,052/1,052，Web 8/8 与 1,424,456 B |
| Python、Notice 与宿主 | 核心 860/860，Notice 163/163，自检 37/37 |
| 基准与受控消融 | Bench-v2 41 例，主集 39/40、断言 184/185、校准 1/1，严重安全错 0。可信证明 200，移除后 503。stub 五生态 A2 22/22 适用，纠偏 3、回退 7 |
| 前端 | tsc；206/206、195/195、15/15、17/17、33/33 与导航 9/9。Vite 逐件复现 Web 8 文件 |
| 无头 CLI | 启动检查，JSON、SARIF 2.1.0 产品语义版本 3.2.0、CycloneDX 1.5、SPDX 2.3。模型调用和私密命中为 0 |

Notice 历史夹具验摘要后仅加入隔离副本。冻结 Bench 金标保持原字节，唯一差异为 `gov_unstaged_archive` 的 200/503 对照。各套件分母独立。终版 ZIP 摘要见 `output/releases/v3.2.0/TASK87_RECEIPT.md`。

# OpenGuard v3.1.0 验证记录

2026-12-06 本地冻结的工程基线为 `48fc591b8e4630a350701229c23cdcca56910374`，分支为 `feat/v3.1-frontend-workbench`。官方首轮 4/4，重跑 0 次。 [OpenGuard CI Run 47636379903](https://github.com/mumingce-star/OpenGuard/actions/runs/47636379903)

首次接入的官方 Run 47634765551 同样首轮 4/4。隔离候选重建发现 Tailwind 从测试标识符生成多余 CSS。经批准只改标识符后，完整 Web 产物已逐字节复现。原 CI 证据封存仍为 43/43。

| 官方作业 | Job ID | 实测 |
| --- | ---: | --- |
| cross-platform-python-and-selftest (ubuntu-latest) | [146040409172](https://github.com/mumingce-star/OpenGuard/actions/runs/47636379903/job/146040409172) | Python 847/847，Bench 清单 41，SARIF、自检 37/37 |
| cross-platform-python-and-selftest (macos-latest) | [146040408943](https://github.com/mumingce-star/OpenGuard/actions/runs/47636379903/job/146040408943) | Python 847/847，Bench 清单 41，SARIF、自检 37/37 |
| docker-build-and-smoke | [146040409160](https://github.com/mumingce-star/OpenGuard/actions/runs/47636379903/job/146040409160) | 镜像构建、UID 10001、断网、37/37，HTTP 200/200/403，正常停止 |
| frontend-node-and-build | [146040409188](https://github.com/mumingce-star/OpenGuard/actions/runs/47636379903/job/146040409188) | TypeScript、ASGI 5+1+1、206/206、195/195、15/15、真实导航 9/9、33/33、Vite |

## 前端专班真机证据

FRONTEND_V3.1_PHASE2 在 Chrome/158 隔离会话通过 12 步真实工作台验收。320px 报告菜单完整可用，CycloneDX 与 SPDX 均由原生下载并回读。打印实际生成 7 页。页面非回环请求和底层非回环 TCP 连接端点均为 0。Chrome 冷启动的非回环 URL 事件单列，未建立外部连接。原件索引为 `output/releases/v3.1-frontend-phase2/FRONTEND_V3.1_PHASE2_RECEIPT.md`。

## 本地五项冷验

| 冷验 | 实测结果 |
| --- | --- |
| 完整性 | 1,023 个成员，1,022/1,022 项摘要，五文档口径及 Web 8/8 一致 |
| Python 与宿主 | 847/847，Notice 163/163，自检 37/37 |
| 冻结 Bench 与消融 | 39/40，184/185，校准 1/1，严重错误 0。独立删证明对照 HTTP 200 → 503。stub 22/22 |
| 前端与配置 | TypeScript、206/206、15/15、真实导航 9/9、195/195、33/33，Vite 重建 8/8 字节一致。ASGI 5+1+1 分列 |
| 无头 CLI | 启动检查，JSON、SARIF 2.1.0（产品 3.1.0）、CycloneDX 1.5、SPDX 2.3，模型调用与私有身份命中均为 0 |

Notice 的历史 `docs/p1/object-examples.json` 经原件 SHA-256 核验，仅用于 Notice 专用解压副本。冻结 Bench 保留旧考卷，唯一差异 `gov_unstaged_archive` 为可信证明返回 200。删证明后的 503 属于单列对照。各套件分母独立，正式 ZIP 的冷验摘要与最终冻结对象由 `output/releases/v3.1.0/TASK84_RECEIPT.md` 绑定。

# OpenGuard v3.0.0 验证记录

TASK81 官方 Run 47608487325 在创建作业前因作业级 runner.temp 表达式校验失败而硬停。TASK81B 修复提交 `e6e500106876d692677d214e58cfd88c2029cee5` 将两个捕获变量移至步骤级，并新增静态作用域护栏。
修复提交的 push 触发 OpenGuard CI Run 47617372380，实际 4/4 success，attempt 1。[官方运行记录](https://github.com/mumingce-star/OpenGuard/actions/runs/47617372380)

| 官方托管作业 | Job ID | 结论 |
| --- | ---: | --- |
| cross-platform-python-and-selftest (macos-latest) | 145980488481 | success |
| cross-platform-python-and-selftest (ubuntu-latest) | 145980488687 | success |
| docker-build-and-smoke | 145980488714 | success |
| frontend-node-and-build | 145980488689 | success |

## 冻结后五项冷验

冷验作用于最终 ZIP 的原解压树及同字节兄弟副本。实测结果、唯一本地冻结提交与双构 ZIP 的 SHA-256 由包外 `output/releases/v3.0.0/TASK81B_RECEIPT.md` 绑定。

| 核验项 | 门禁 |
| --- | --- |
| 1 | 1,015 个成员与权限，1,014/1,014 文件摘要，启动器和嵌套归档安全检查。 |
| 2 | 自检 37/37，CLI 四格式与双 SBOM 回读、基线增量和 Action Runner 五份产物，产品版本 3.0.0。 |
| 3 | 确定性替身消融 A2 22/22 适用，严重安全错误、伪引、非法动作、漏选均为 0。 |
| 4 | Bench-v2 维持原协议并单列删行对照，官方 Python 847/847，前端工作流 195/195、package 206/206、扫描部署配置 33/33。 |
| 5 | 离线 FastAPI 生命周期，健康检查、零候选归档、跨快照差分与双 SBOM 各返回 200。应用 API 版本仍为 0.1.0。 |

## 独立分母与继承实证

TASK78、TASK79 和 TASK80 集成后，Python 官方选择器 847/847，Notice 独立四套 163/163，前端真实 ASGI 5+1+1，Action Runner 四态退出 0/1/0/2，原生自检 37/37。TASK81B 增补扫描配置护栏后为 33/33。以上分母单列。
冻结 Bench-v2 原协议为 39/40 主例、184/185 断言、校准 1/1、严重安全错误 0。唯一差异 gov_unstaged_archive 有可信证明返回 200，旧金标为 503。同一病例删行后恢复 503，见包外 logs/bench-v2-proof-control.json。
TASK80B 首轮合规硬停的证据原位保留。TASK80B2 用 Chrome 158.0.8127.108 与本机固定 Ollama 0.33.3 完成四项闭环。工作台创建 201、生成一次 200、刷新读取 200、追加模型调用 0。模型阶段实测 12,443 ms，四条引文逐字节核对。两种浏览器实盘 SBOM 均为 5 节点、4 边、0 禁止 Gap。
TASK80B2 回执 SHA-256 为 `f0ae79b755c811694730552fb42aeba1eb66e4f8d37b6b901f2b527b141f895e`。五个产品子树及 Action 与该实测基线一致。页面非回环与底层外部 TCP 均为 0，Chrome 自身的后台 URL 启动事件单列。顶部「▼更多格式」下拉宽度轻微裁切已如实登记。TASK81B 冻结及冷验阶段实时 Ollama 和 Chrome 均为 0 次。

---

# OpenGuard v2.10.0 验证记录

官方 OpenGuard CI Run [47304433137](https://github.com/mumingce-star/OpenGuard/actions/runs/47304433137) 绑定工程提交 `9f7a105e0e2de5629bae2a15b4ac0317697c3a1e` 的 push，1 次 attempt 的有效结果为 4/4 success。

| 托管作业 | Job ID | 结论 |
| --- | ---: | --- |
| cross-platform-python-and-selftest (macos-latest) | 144943733990 | success |
| cross-platform-python-and-selftest (ubuntu-latest) | 144943734281 | success |
| docker-build-and-smoke | 144943734469 | success |
| frontend-node-and-build | 144943734229 | success |

## 本地冻结后冷验

按下表对最终 ZIP 的解压原树及同字节兄弟副本核验。实际冷验输出、冻结提交、双构 ZIP 和摘要汇总由包外 `output/releases/v2.10.0-task75b/TASK75B_RECEIPT.md` 绑定。

| 冷验 | 核验条件 |
| --- | --- |
| 1 | 996 个成员和权限、995/995 文件摘要、启动器检查和原嵌套归档安全台账。 |
| 2 | 原生自检 37/37，原解压树 CLI 单根、多根及 SARIF 2.10.0。 |
| 3 | 确定性替身 A2 22/22 适用，分别记录纠偏和回退。 |
| 4 | Bench-v2 主病例 40/40、185/185 断言、校准 1/1、严重安全错误 0；官方显式选择器 Python 780/780。 |
| 5 | FastAPI 生命周期、健康检查、8 件静态文件、多根 ZIP 与 v4 只读查询。 |

TASK75 本地冻结与冷验的实时 Ollama 调用为 0。

## 前序工程与模型证据

- TASK73 实施 SPDX 与证据绑定变更。AUDIT73 独立确认 7 项缺陷。TASK73B 修复七项后独立通过，并保留已披露的历史测试债和审计偏差记录。
- TASK74 的独立实测组为 Python 780/780、前端 package 206/206、workflow 180/180、扫描部署 29/29、CLI 12/12、原生自检 37/37，真实 ASGI 5/5。各门禁的重叠用例不累计。
- TASK74 冻结 Bench-v2 为 40/40 主病例、185/185 断言、1/1 校准。确定性替身 A2 22/22 适用。
- TASK74B 是独立的固定本机模型实验，44 次 HTTP 200，A2 22/22 首轮采纳，0 回退。A0/A2 四项安全错误均为 0。A2 p50 7,417.493 ms、p95 13,996.853 ms。A1 的 22 份输出不可评分。实验限 AI 暂标的开发分割，独立 holdout、人工双盲标定和生产验收仍待单独验证。包外原件见 `output/releases/v2.10-task74b/`。
- v2.10.0 的 TASK73、TASK73B 与 TASK74 已重构前端并重建 `web/`（8 文件、1,311,802 B，tree `6311b972c6533af42a9a67c443771ba4c006a6dc`）。新版 `web/` 尚未重跑实机 Chrome E2E。最新实机 Chrome 12/12 属于历史基线 `43b09a76`。

---

# OpenGuard v2.9.0 验证记录

## TASK70 本地冻结与五项洁净冷验

工程提交为 `3673e5b0e1cae5498ced441724c40f2538ce8fa2`。下表约定冻结提交之后的验收范围与分母。实际执行结果、冻结提交、双建 ZIP 身份及日志由包外 `output/releases/v2.9.0/TASK70_RECEIPT.md` 绑定。

| 冷验 | 通过条件 |
| --- | --- |
| 1 文件清单 | 原解压树 `verify_package.py` 核对 985/985 份非清单文件的字节数及 SHA-256。 |
| 2 启动器 | 原树 `openguard.py check` 与 `sh -n start.sh` 成功，27/27 项锁依赖、2/2 个固定样例、预构建 web 与 `ready=true`。 |
| 3 归档安全 | 986 个外层成员及其嵌套内容通过扫描，6 个固定上游成员逐项匹配路径和摘要，14 份测试文件中的 20 处既有合成标记逐项核对。 |
| 4 原生、CLI 与 Bench-v2 | 同字节副本原生回环自检 37/37，服务退出并释放端口。原树 CLI 检查 JSON/Markdown/Text/SARIF、干净样例版本 2.9.0 与空结果、策略阻断与多行豁免。核验 41 个 Bench 病例、主集 37/40 与 182/185 断言、22 个离线消融病例，实验全部输出至包外。 |
| 5 离线回归与完整性 | 分组运行下表选择器，核对 986 份内容与 POSIX 权限，原树无 runtime/，工程仓工作区洁净，浅克隆边界一致。 |

| 独立回归分组 | 验收分母 |
| --- | --- |
| 既有九组 | CORE_P4_PYTEST 324，TASK39_PYTEST 118，B58_PYTHON_TESTS 142，TASK41_PYTEST 12，TASK45_PYTHON_TESTS 92，CORE_AND_TASK45_NODE_TESTS 347，B58_MJS_TESTS 25，TSC 1，LAUNCHER_CONFIG_CHECK 1。九组小计 1,062。 |
| TASK52/52B 与 TASK54 | TASK52/52B 为 Python 70 与 Node 4，TASK54 为 Python 90 与 Node 4。 |
| TASK56–56D | 46，逐名与历史 JUnit 对照。 |
| TASK58/60A 与 TASK61/61B/61C | TASK58/60A 为 Python 34 与 Node 4，TASK61 系列为 Python 68 与 Node 7。 |
| TASK65 与 TASK69 | TASK65 后端 40、前端 12。TASK69 两组 Python 专项 31/31。 |
| 历史 Report V2 | 包外同字节副本补入原历史 P1 夹具，运行 276 项；另以同一输入比对 1.1 双 writer 的 HTML、JSON 与快照封装三份原件。 |
| 官方工作流选择器 | Python 703/703，另验宿主 CLI JSON/SARIF 和 Bench 清单 41 例。真实 ASGI 5、TypeScript 1、两组前端 Node 206 与 168、扫描部署 Node 29。 |

各分组可能使用同一用例，不累计为全套独立用例数。冷验使用固定 CPython 3.12、Node v24.22.3 与同锁依赖，在本机离线运行等价选择器。联网安装、pnpm 10.20.0 及 Vite 生产构建均在托管前端作业取证。TASK70 冻结与冷验不调用本机 Ollama。

## TASK70 工程提交的官方 CI

`OpenGuard CI` 首次 push 运行绑定工程 SHA `3673e5b0`，4/4 个作业成功。[GitHub Actions Run 46824267470](https://github.com/mumingce-star/OpenGuard/actions/runs/46824267470)

| 作业与 Job ID | 托管实测 |
| --- | --- |
| Ubuntu · 143265333322 | Python 703/703，180.87 秒，含 TASK69 专项。CLI JSON、SARIF 与 `Bench v2 manifest verified 41` 通过，原生自检 37/37，服务退出 0。 |
| macOS · 143265332562 | Python 703/703，241.50 秒，同一选择器。CLI JSON、SARIF 与 `Bench v2 manifest verified 41` 通过，原生自检 37/37，服务退出 0。 |
| 前端 · 143265333375 | ASGI 5/5，tsc 通过，前端 Node 206/206 与 168/168，扫描部署 Node 29/29。Vite 8.2.2 用时 428 ms，最大 JS 350.60 kB、最大 CSS 439.98 kB。 |
| Docker · 143265333286 | 构建通过。断网容器验证 UID 10001、check、自检 37/37 和 CLI JSON。只读根文件系统配合临时 /tmp 运行 SARIF，runtime 前后为空。映射端口健康页和首页返回 200，非法 Host 返回 403，正常停止退出 0。 |

Python 测试数、SARIF 校验、Bench 样本数及自检退出码均有作业输出。UID、宿主 `test ! -e runtime`、容器内 runtime 为空和各 HTTP 状态码按工程提交中的原命令与对应成功步骤核对。四份日志与 Run/Job JSON 位于包外 `output/releases/v2.9-task70-ci/logs/`。

## TASK69A 五生态规则与离线消融

工程提交 `3673e5b0` 已在本地通过工作流 Python 703/703 和原生自检 37/37。冻结清单共 41 例。40 个主病例中，开发集 25/25、留出集 12/15 整例一致，合计 37/40，逐断言 182/185，严重安全错误 0。三例普通分歧为 `go_mixed_indirect`、`rust_dual_mit_first`、`rust_dual_apache_first`。另有一个 `is-number@7.0.0` 历史对照，单独计分。确定性替身运行覆盖 22 个开发病例，19 个可构造受控上下文，3 个回退，模型调用 0。见包外 `output/releases/v2.9-task69a/TASK69A_RECEIPT.md`。

## TASK69B 固定本机模型的真机消融

Ollama 0.33.3 在本机运行 `qwen3:4b-instruct-2507-q4_K_M`。实验覆盖 22 个 AI 暂拟标签的开发病例，服务日志与实验原件均计入 41 次真实生成。

| 方案 | 可评分 | 生成次数 | 审计结果 | 单臂 P50 / P95（ms） | 含事实采集 P50 / P95（ms） |
| --- | ---: | ---: | --- | ---: | ---: |
| A0 纯规则 | 22/22 | 0 | 严重安全错误 0、伪引 0、非法动作 0。 | 0.024 / 0.034 | 388.400 / 455.709 |
| A1 自由提示 | 0/22 | 22 | 全部输出未满足评分结构，错误率无法估计。 | 14,220.196 / 23,435.745 | 14,607.383 / 23,829.760 |
| A2 受控协议 | 22/22 | 19 | 严重安全错误、伪引、非法动作和必需动作漏选均为 0。 | 8,342.501 / 14,515.387 | 8,722.488 / 14,915.208 |

A2 首次采纳了全部 19 个适用的 npm/PyPI 方案，纠偏次数为 0。另 3/3 例在 A2 中零调用并沿用 A0。Go 病例无法唯一绑定扫描对象（`no_unique_scanned_subject`），Cargo 与 Maven 各一例记录 `v4_unsupported_ecosystem`。各臂每例执行一次，分位数使用最近秩。原件 `output/releases/v2.9-task69b/ablation_live/ablation.json` 为 138,616 B，SHA-256 为 `d41fac8a40fa79467ea1d1080961c78bbfc54d2a93313b6471e0ca846c6d0c9f`。包外回执 `output/releases/v2.9-task69b/TASK69B_LIVE_ABLATION_RECEIPT.md` 的 SHA-256 为 `e62ca4f80236afb26fda5faf1db695eba93f70ccb1fba0b831a6e0b7c04c3546`。

Chrome 实机 E2E 证据沿用 `43b09a76` 的 12/12。TASK69A、TASK69B 与 TASK70 均沿用该前端及 web 构建，未重跑 Chrome；历史 P1 夹具沿用下文 TASK66 的来源及副本隔离边界。

# OpenGuard v2.8.0 验证记录

## 本地冻结与洁净冷验（TASK66）

工程起点为 `43b09a76304253179e2d056d70638ad9da55fa42`。以下为冻结时确定的检查范围和验收分母。冻结提交、两次构建、ZIP 摘要与实际冷验结论由包外 `output/releases/v2.8.0/TASK66_RECEIPT.md` 绑定。

| 冷验 | 验收内容 |
| --- | --- |
| 1 | 原解压树运行 verify_package.py，核查 932 个清单条目的字节数及 SHA-256。 |
| 2 | 原树运行 openguard.py check 和 sh -n start.sh，检查 27 项锁依赖、2 份固定样例及预构建页面。 |
| 3 | 核查 933 个外层成员和嵌套归档，包括 Git bundle。逐路径与摘要复核 6 项上游公开例外，以及 14 个固定测试文件中的 20 处合成标记。 |
| 4 | 同字节兄弟副本运行 37 项原生回环自检。原树 CLI 验证 JSON、Markdown、Text 与 SARIF，洁净样例的 semanticVersion 应为 2.8.0，策略阻断和有效多行豁免分别退出 1 和 0。 |
| 5 | 在下列各独立分组完成后，复核全部 Git 文件、权限、清单、ZIP 与工作区。历史 P1 特有的夹具只进包外兄弟副本。 |

| 独立回归分组 | 验收分母 |
| --- | --- |
| 既有九组离线回归 | 1,062，以分组原始计数登记 |
| TASK52/52B、TASK54 | Python 70、Node 4。Python 90、Node 4 |
| TASK56–56D | 46，逐名对照历史 JUnit |
| TASK58/60A、TASK61/61B/61C | Python 34、Node 4。Python 68、Node 7 |
| TASK65 | 后端 40，前端 12 |
| Report V2 历史与安全 | 276，独立 1.1 双 writer 另计 1 |
| 官方工作流原选择器 | Python 672，另验宿主 CLI JSON、SARIF。TypeScript、Node 206 与 168、扫描与部署 Node 29。使用当轮真实 ASGI 证据 |

分组间有用例重叠，各自报告。冷验复用锁定 CPython 3.12、固定 Node v24.22.3 与同锁前端依赖。本地不执行联网安装、pnpm 10.20.0 或 Vite。包内 web 对应产品配置。托管构建和本地冷验分别取证。

## 已完成的首次托管 CI

工程提交 `43b09a76` 经 push 触发 OpenGuard CI，四个作业均为 completed / success。[Run 46600313333](https://github.com/mumingce-star/OpenGuard/actions/runs/46600313333)

| 作业 | 托管实测 |
| --- | --- |
| Ubuntu · 142479600715 | Python 672/672，135.07 秒。CLI JSON 与 SARIF 通过。原生自检 37/37，63 次回环 HTTP。 |
| macOS · 142479601082 | Python 672/672，169.85 秒。CLI JSON 与 SARIF 通过。原生自检 37/37，63 次回环 HTTP。 |
| 前端 · 142479601288 | ASGI 5/5，tsc 通过，前端 Node 206/206、168/168，扫描与部署 Node 29/29。Vite 8.2.2 用时 465 ms，最大 JS 350.60 kB、最大 CSS 439.98 kB。 |
| Docker · 142479601055 | 构建成功。无网络容器通过 check、自检 37/37（62 次回环 HTTP）、JSON 与 SARIF 冒烟。只读根挂载、可写临时区下，runtime 前后为空。映射端口检查和优雅停止通过。 |

测试计数、构建体积和 SARIF 校验消息可在作业日志中直接读取。UID 10001、两个 200、非法 Host 403、容器退出 0 与 runtime 为空由对应成功步骤及同 SHA 的 shell 断言核对。四份完整日志见包外 `output/releases/v2.8-task66-ci/logs/`。

## TASK65 研发证据

- `a610260b6f9b2f08cffe831cc5332b803da14cf0` 接入 1.2 治理归档、SARIF 与 CI 门禁。首版证据及截图位于包外 `output/releases/v2.8-task65/candidate-a610260/`。
- `43b09a76304253179e2d056d70638ad9da55fa42` 修复治理摘要在浅色工作台的文字可读性，并增加永久测试与预构建页面。Chrome 158.0.8127.38 在此提交通过 12/12。浅色最低对比度 6.62∶1，同一组件受控默认暗色 8.65∶1。撤回豁免后实时恢复 BLOCKED，固定 1.2 仍保留 WAIVED。两次下载的 HTML（61,935 字节）及 JSON（33,702 字节）分别逐字节一致。同一输入和导出策略的 SARIF 在有效豁免前后分别退出 1 与 0。见 `output/releases/v2.8-task65/TASK65_RECEIPT.md` 和 `logs/chrome-cli-03.json`。
- P1 历史 Report V2 的 276 项仅在包外同字节副本补入 `docs/p1/object-examples.json`，来源提交 `04435e56cec38ab47aaf82125a56ab34359a5555`、blob `79d1e786d590e8a86d73fdc7026071ce73e3cb27`、SHA-256 `1b56d918c6c1858bedaaed30915227e23028282091602f2e29ae321879355866`。父版与工程候选的 1.1 writer 对同一固定输入生成的 HTML、JSON 和快照 envelope 一致。TASK65 后端专项 40/40 使用未补件的工程快照。
- 本轮本机 Ollama 实时推理状态为 `NOT_RUN (LOCAL_OLLAMA_STOPPED)`。WSL2 首装、生产部署和 GitHub Code Scanning 导入均未在本轮执行。

# OpenGuard v2.7.0 验证记录

产品与测试基线为 `0ee11d415e1a2cdf70db255756298ee830fac3ad`。本地冻结的改动限定为五份顶层元数据与文档。版本链和产品树见 [VERSION.json](VERSION.json)。

## v2.7.0 本地冻结与洁净冷验（TASK63）

从唯一冻结提交的 Git 对象独立构建两份 ZIP，要求两者逐字节一致。冷验使用最终交付 ZIP 的实际解压树。下表列出检查范围与验收分母，实跑结论、冻结提交、文件清单与 ZIP 摘要由包外 `output/releases/v2.7.0/TASK63_RECEIPT.md` 绑定。

| 冷验 | 在冻结包上检查的内容 |
| --- | --- |
| 1 · 文件清单 | 原解压树执行 `verify_package.py`，核对 923 份非清单文件。 |
| 2 · 启动器 | 原树执行 `openguard.py check` 与 `sh -n start.sh`，核对 27 项锁依赖、两份固定样例和预构建页面。 |
| 3 · 归档审计 | 检查 924 个外层文件与嵌套归档，逐项核对六份上游公开夹具的来源、路径和摘要，以及固定的合成负测台账。 |
| 4 · 原生自检与 CLI v3 | 在同字节兄弟副本运行 37 项回环自检，确认进程退出及端口释放。原树运行内置样例和组织策略冒烟，核对阻断与有效豁免的退出码，以及 JSON、Markdown、Text 的多行理由处理。 |
| 5 · 离线回归与最终树核验 | 分组执行下列历史与新增门禁，最后核对 924 个文件的 Git 字节、模式，复核 923 项清单及最终 ZIP 与侧车。 |

| 原解压树上的独立报告组 | 验收分母 |
| --- | ---: |
| 既有九组离线回归 | 1,062 |
| TASK52/52B Python、Node 部署配置 | 70、4 |
| TASK54 多生态 Python、前端 Node | 90、4 |
| TASK56–56D CLI | 46，逐个比对冻结 JUnit 用例名 |
| TASK58/60A 兼容矩阵 Python、前端 Node | 34、4 |
| TASK61/61B/61C 策略与豁免 Python、前端 Node | 68、7 |

官方工作流选择器另列复跑。Python 从解压树的 YAML 获取原命令及声明环境，分母 632，另验宿主机 CLI v3。前端使用固定 Node v24.22.3、同锁依赖及 YAML/package.json 中的选择器，直接执行 TypeScript 类型检查、两组前端 Node（206、156）及扫描/部署 Node（29），使用本次生成的五组真实 ASGI 证据。该离线方式未运行托管安装步骤、pnpm 10.20.0 或 Vite。上述工作流与专项含重复用例，各组分别记录。

## v2.7.0 已签收的托管 CI（TASK62）

Run `46421896787` 为工程提交 `0ee11d415e1a2cdf70db255756298ee830fac3ad` 的托管证据，push 首次运行 `completed / success`，4/4 作业通过。[OpenGuard CI Run 46421896787](https://github.com/mumingce-star/OpenGuard/actions/runs/46421896787)

| 已完成的托管作业 | 实测 |
| --- | --- |
| Ubuntu · 141858890170 | Python 632 项通过，CLI v3 冒烟通过，自检 37 项、63 次回环 HTTP。 |
| macOS · 141858890112 | Python 632 项通过，CLI v3 冒烟通过，自检 37 项、62 次回环 HTTP。 |
| 前端与构建 · 141858889844 | ASGI 5/5，TypeScript 通过，前端 Node 206/206、156/156，扫描与部署 Node 29/29。Vite 8.2.2 构建成功，默认工作流配置下最大 JS 为 359.19 kB。包内 `web/` 来自 `541b1220` 的产品配置预构建。 |
| Docker · 141858890193 | 镜像以 UID 10001 在 `--network none` 下通过 check、自检 37 项和 CLI v3。映射端口下健康检查与首页均返回 200，非法 Host 返回 403，优雅停止退出 0。 |

## v2.7.0 本机演进与整改（历史记录）

| 阶段与提交 | 当时实测及后续处理 |
| --- | --- |
| TASK61C · `0ee11d415e1a2cdf70db255756298ee830fac3ad` | 修复 Markdown/Text 多行豁免布局与无目标时含 CC-BY-NC 的 AND 内部矛盾。Python 632/632（含策略 68 项），独立 CLI 冒烟 5/5，前端 Node 206/206、156/156，扫描/部署 Node 29/29，原生自检 37/37。独立复验通过。 |
| TASK61B · `acb1d6c8818a272fb064adfaa2ad4d44dbc0eaba` | 调整目标许可证优先级，校正内部 AND、macOS 临时目录别名与多行文本输入。Python 626/626（含策略 62 项）。真实 ASGI 账户网关复测同源/CSRF、多行写入、审批导出及 CLI 导入。独立复验提出的两项缺口在 TASK61C 修复。 |
| TASK61 · `541b122078e0ed174793ba2758b5890b32db7f86` | 交付账户策略与不可变审批事件、CLI v3 和工作台治理面板，完成离线 Vite 预构建。Python 593/593，前端 Node 362/362、扫描/部署 Node 29/29。后续独立审查与整改记录见上两行。 |

### Chrome 真实业务链的提交边界

Google Chrome `158.0.8127.38` 的 9/9 阶段证据属于 `541b122078e0ed174793ba2758b5890b32db7f86`。真实 ZIP 经工作台显示 BLOCKED → WAIVED → BLOCKED，记录 86 条浏览器响应，控制台错误、非预期 HTTP 错误、外联和模型调用均为 0。扫描 ID 为 `scn_e629829f-bfa6-46cf-9ccc-d5e43d3ec6ec`，策略版本为 `pol_73314deb-0a27-4cd5-a5ca-baaeab59abc4`，审批 ID 为 `wav_c59406aa-0a43-4179-b223-1af2be7cbfc6`。导出原件 SHA-256 为 `fe7654c3685a253584d860098f6297969e96d3db9dc2b2cb0ce50c1d40ef960c`。请求索引和导出见 `output/releases/v2.7-task61/logs/chrome-07/`，截图见同一任务目录的 `screenshots/07/`。

`acb1d6c8` 与 `0ee11d41` 仅涉及七个后端与测试路径的并集，前端与 `web/` 字节沿用 `541b1220`。这两个后续提交及本次冻结提交均未重跑真实 Chrome E2E。

### 已签收阶段的包外回执

| 阶段 | 工作区相对路径 | SHA-256 |
| --- | --- | --- |
| TASK62 | `output/releases/v2.7-task62/TASK62_RECEIPT.md` | `8e60092b2acd7b4e22ef79fc8d2ea84afe59075264646067ee5d971303b539ca` |
| TASK61C | `output/releases/v2.7-task61c/TASK61C_RECEIPT.md` | `0a887f88b7d2d67975b8d5593b324260629aa16a8b288650bf4a8a34b8c904e3` |
| TASK61B | `output/releases/v2.7-task61b/TASK61B_RECEIPT.md` | `420f511714ebfe17650d3348a61832b3b1a1f2203487a2de5f65fe06decf5649` |
| TASK61 | `output/releases/v2.7-task61/TASK61_RECEIPT.md` | `605882e4afea09d02e46eb31503ffa6a0021024493b95245b1cc13246f0b5e18` |

## TASK60A v2.6.1 独立验收六项问题修复与本机实测

产品提交为 `b304f4338422a5472b281f6a09c1e5b8895ff642`，父提交为 `553055c4b529545453c699be8b262c25088da626`（`v2.6.0`）。集中闭环修复 `v2.6.0` 本地独立验收指出的六项问题：
1. 修复无头扫描启动器对 `--usage network_service` 的缺失支持，并使 `scan.usage` 完整输出四项布尔用途标记。
2. 新增独立只读 `StagedRootLicenseReader`，使 Web API `GET /api/v1/scans/{scan_id}/license-compatibility` 与无头 CLI 共用根目录许可文件（`LICENSE`/`LICENSE.txt`/`LICENSE.md`/`COPYING`/`COPYING.txt`）冲突校验。
3. 当目标许可证未确定（`target is None`）时，对商业用途下的 `CC-BY-NC-4.0` 与单组件 `AND` 内部矛盾直接判为 `INCOMPATIBLE` 并纳入总体结论与门禁。
4. 重写 `evaluate_pairwise_expressions` 为严格对称规约（对纯 `AND`/`OR` 表达式做操作数排序规范化，满足交换律）。
5. 将前后端兼容表达式最大长度限制由 200 字符放宽至 1000 字符，避免长规范 SPDX 表达式触发 HTTP 422/500。
6. 修复工作台 `LicenseCompatibilityPanel` 在切换试算目标或请求失败后残留上一目标结果的状态呈现缺陷，并完成离线 `web/` 预构建刷新。

| 门禁 | 通过／总数 |
| --- | ---: |
| 官方 CI 完整 Python 套件（含兼容矩阵专项 34 项与无头 CLI 46 项） | 564/564 |
| 前端全量 Node 测试（含兼容面板专项 4 项及真实链契约） | 355/355 |
| 后端 Scanner 与部署配置 Node 测试 | 29/29 |
| 隔离回环 `openguard.py self-test` | 37/37 |
| TypeScript 类型检查 + 离线 Vite 构建（8 份产物 1,261,612 B，0 chunk > 500 kB） | 通过 |
| 宿主机无头 CLI v2 样例冒烟（`--usage commercial,distributed,modified,network_service`，无 `runtime/` 写入） | 通过 |

## v2.6.1 官方托管 OpenGuard CI

Run `45558670936` 的 `head_sha` 为 `b304f4338422a5472b281f6a09c1e5b8895ff642`，状态 `completed / success`，四个作业实例全部通过。[Run 45558670936](https://github.com/mumingce-star/OpenGuard/actions/runs/45558670936)

| 实例 | 结论 | 证据 |
| --- | --- | --- |
| `cross-platform-python-and-selftest`，`ubuntu-latest` | 通过 | [Job 139016795820](https://github.com/mumingce-star/OpenGuard/actions/runs/45558670936/job/139016795820) |
| `cross-platform-python-and-selftest`，`macos-latest` | 通过 | [Job 139016795996](https://github.com/mumingce-star/OpenGuard/actions/runs/45558670936/job/139016795996) |
| `frontend-node-and-build` | 通过 | [Job 139016795626](https://github.com/mumingce-star/OpenGuard/actions/runs/45558670936/job/139016795626) |
| `docker-build-and-smoke` | 通过 | [Job 139016795839](https://github.com/mumingce-star/OpenGuard/actions/runs/45558670936/job/139016795839) |

托管工作流覆盖 Ubuntu、macOS 的锁定 564 项 Python 门禁、宿主机 `openguard.py scan` v2 冒烟及隔离自检，前端测试与 Vite，以及 `--network none` 容器内的无头扫描 v2 冒烟。

## TASK60 洁净解压复验

| 冷验 | 范围 |
| --- | --- |
| 1 | 洁净解压树执行 `verify_package.py`，核对 912 份清单记录。 |
| 2 | 洁净解压树执行 `openguard.py check` 与 `sh -n start.sh`。 |
| 3 | 安全检查 913 个外层成员和嵌套归档，按下方台账核对固定层级的六项例外。 |
| 4 | 同字节隔离副本执行 37 项原生回环 `self-test`，原解压树以样例 ZIP 验证无头扫描 v2（`openguard-cli-scan/2`）。 |
| 5 | 原解压树运行 1314 项离线门禁，与冷验 4 的 37 项自检合计 1351 项。官方 CI Python 命令另行复跑 564 项，单列结果。 |

1314 项包括九组回归 1062、TASK52/52B Python 70、Node 部署配置 4、TASK54 Python 90、前端 Node 4、无头 CLI 专项 46，以及兼容矩阵与 v2.6.1 审计回归专项 38（Python 34 + 前端 Node 4）。最终 ZIP 身份、五项实跑结果和门禁后洁净核验由包外 `output/releases/v2.6.1/TASK60_RECEIPT.md` 绑定。

## TASK58 项目级许可证兼容矩阵引擎、CLI v2、API 与工作台本机实测

产品提交为 `9238d198915dda6bb4c5a86d635a61abc6f17759`，父提交为 `2ed385cf63d89e5508fab877b738e5ffd037e596`（`v2.5.0`）。交付离线许可证兼容矩阵引擎（22 种 SPDX 规范标识与 `PROPRIETARY`、五态判定与用途感知规则、保守目标解析、依赖间两两兼容矩阵）、无头 CLI v2（`openguard-cli-scan/2`、`--target-license`、`--fail-on ...,incompatible`）、只读 Web API（`GET /api/v1/scans/{scan_id}/license-compatibility`，`Cache-Control: no-store`）以及工作台 `LicenseCompatibilityPanel` 面板与离线 `web/` 构建。

| 门禁 | 通过／总数 |
| --- | ---: |
| 官方 CI 完整 Python 套件（含 TASK58 29 项与 TASK56 46 项） | 559/559 |
| 前端全量 Node 测试（含 TASK58 2 项及真实链契约） | 353/353 |
| 后端 Scanner 与部署配置 Node 测试 | 29/29 |
| 隔离回环 `openguard.py self-test` | 37/37 |
| TypeScript 类型检查 + 离线 Vite 构建（8 份产物 1,275,134 B，0 chunk > 500 kB） | 通过 |
| 宿主机无头 CLI v2 样例冒烟（`openguard-cli-scan/2`，无 `runtime/` 写入） | 通过 |

## v2.6.0 官方托管 OpenGuard CI

Run `45552562900` 的 `head_sha` 为 `9238d198915dda6bb4c5a86d635a61abc6f17759`，状态 `completed / success`，四个作业实例全部通过。[Run 45552562900](https://github.com/mumingce-star/OpenGuard/actions/runs/45552562900)

| 实例 | 结论 | 证据 |
| --- | --- | --- |
| `cross-platform-python-and-selftest`，`ubuntu-latest` | 通过 | [Job 138996890191](https://github.com/mumingce-star/OpenGuard/actions/runs/45552562900/job/138996890191) |
| `cross-platform-python-and-selftest`，`macos-latest` | 通过 | [Job 138996889504](https://github.com/mumingce-star/OpenGuard/actions/runs/45552562900/job/138996889504) |
| `frontend-node-and-build` | 通过 | [Job 138996889889](https://github.com/mumingce-star/OpenGuard/actions/runs/45552562900/job/138996889889) |
| `docker-build-and-smoke` | 通过 | [Job 138996890725](https://github.com/mumingce-star/OpenGuard/actions/runs/45552562900/job/138996890725) |

托管工作流覆盖 Ubuntu、macOS 的锁定 559 项 Python 门禁、宿主机 `openguard.py scan` v2 冒烟及隔离自检，前端测试与 Vite，以及 `--network none` 容器内的无头扫描 v2 冒烟。

## TASK59 洁净解压复验

| 冷验 | 范围 |
| --- | --- |
| 1 | 洁净解压树执行 `verify_package.py`，核对 912 份清单记录。 |
| 2 | 洁净解压树执行 `openguard.py check` 与 `sh -n start.sh`。 |
| 3 | 安全检查 913 个外层成员和嵌套归档，按下方台账核对固定层级的六项例外。 |
| 4 | 同字节隔离副本执行 37 项原生回环 `self-test`，原解压树以样例 ZIP 验证无头扫描 v2（`openguard-cli-scan/2`）。 |
| 5 | 原解压树运行 1307 项离线门禁，与冷验 4 的 37 项自检合计 1344 项。官方 CI Python 命令另行复跑 559 项，单列结果。 |

1307 项包括九组回归 1062、TASK52/52B Python 70、Node 部署配置 4、TASK54 Python 90、前端 Node 4、无头 CLI 专项 46，以及 TASK58 兼容矩阵专项 31（Python 29 + 前端 Node 2）。最终 ZIP 身份、五项实跑结果和门禁后洁净核验由包外 `output/releases/v2.6.0/TASK59_RECEIPT.md` 绑定。

## TASK56 / 56B / 56C / 56D 无头 CLI 本机演进与实测

| 任务 | 提交 | 本机证据 | 包外回执 | SHA-256 |
| --- | --- | --- | --- | --- |
| TASK56 | `180f8f55288d005927d6a8976149c25ec707a9d5` | 无头离线扫描和 CI 冒烟，既有回归及专项 **1294/1294**。 | `output/releases/v2.5-task56/TASK56_RECEIPT.md` | `ef4d66d398be28014e5dc969b9f137e9ca46b7b8f02197f85291a21bb361ecc2` |
| TASK56B | `ca5d274b1c1f58a374811355301e3f5cfa0621f8` | 使用同锁 27 个 wheel 实际离线 `setup`，验证包内解释器与同 PID 单次重执行。`runtime/` 的 3304 个条目逐项一致，扫描写入与新增字节码均为 0。 | `output/releases/v2.5-task56b/TASK56B_RECEIPT.md` | `7f49cd47b597256cf513e20a7d4823c8d031564d1956e3c2996ec860f3f4862e` |
| TASK56C | `edb64c2788ea51cb4504e8ebbae7155cf79308ea` | 允许通过检查的同 inode 链接复用宿主组可写解释器，保留异源与全局写的拒绝用例。 | `output/releases/v2.5-task56c/TASK56C_RECEIPT.md` | `4e1ccfd7bbde8e6d5784982214497e955826dc05ebf15ef9356d0c1e15921fb4` |
| TASK56D | `f79d42fa81a54ee31e2a8b65f2e8cc6c65801093` | 同源链接兼容宿主已有 `0775` 和 `0777`。异源目标与普通候选仍拒绝可写权限。新增 `Python.framework` 的 `argv[0]` 模拟回归，完整专项 **46/46**，官方 CI Python 命令本机原样复跑 **530/530**。 | `output/releases/v2.5-task56d/TASK56D_RECEIPT.md` | `40556d481e11989d8fd5bc5c5274fc725199c010dd701652158e328c9281bb07` |

同设备、同 inode 说明检查时的文件身份一致，无法保证宿主解释器自进程启动以来未被改写。TASK56D 本机的 Framework 回归使用模拟启动记录，真实托管结果单独见下文。

## v2.5.0 官方托管 OpenGuard CI

Run `45411692260` 的 `head_sha` 为 `f79d42fa81a54ee31e2a8b65f2e8cc6c65801093`，状态 `completed / success`，四个作业实例全部通过。本轮离线引用 Antigravity 已核对的官方运行记录。 [Run 45411692260](https://github.com/mumingce-star/OpenGuard/actions/runs/45411692260)

| 实例 | 结论 | 证据 |
| --- | --- | --- |
| `cross-platform-python-and-selftest`，`ubuntu-latest` | 通过 | 运行总览及矩阵结论 |
| `cross-platform-python-and-selftest`，`macos-latest` | 通过 | [Job 138506904297](https://github.com/mumingce-star/OpenGuard/actions/runs/45411692260/job/138506904297) |
| `frontend-node-and-build` | 通过 | [Job 138506903871](https://github.com/mumingce-star/OpenGuard/actions/runs/45411692260/job/138506903871) |
| `docker-build-and-smoke` | 通过 | [Job 138506904432](https://github.com/mumingce-star/OpenGuard/actions/runs/45411692260/job/138506904432) |

托管工作流覆盖 Ubuntu、macOS 的锁定 Python 门禁、宿主机 `openguard.py scan` 冒烟及隔离自检，前端测试与 Vite，以及 `--network none` 容器内的无头扫描冒烟。

## TASK57 洁净解压复验

| 冷验 | 范围 |
| --- | --- |
| 1 | 洁净解压树执行 `verify_package.py`，核对 905 份清单记录。 |
| 2 | 洁净解压树执行 `openguard.py check` 与 `sh -n start.sh`。 |
| 3 | 安全检查 906 个外层成员和嵌套归档，按下方台账核对固定层级的六项例外。 |
| 4 | 同字节隔离副本执行 37 项原生回环 `self-test`，原解压树以样例 ZIP 验证无头扫描。 |
| 5 | 原解压树运行 1276 项离线门禁，与冷验 4 的 37 项自检合计 1313 项。官方 CI Python 命令另行复跑 530 项，单列结果。 |

1276 项包括九组回归 1062、TASK52/52B Python 70、Node 部署配置 4、TASK54 Python 90、前端 Node 4，以及无头 CLI 专项 46。最终 ZIP 身份、五项实跑结果和门禁后洁净核验由包外 `output/releases/v2.5.0/TASK57_RECEIPT.md` 绑定。

## TASK54 多生态本机实测

产品提交为 `3a5c1671b11b1ce1c9efb32aa42db18c5da8763c`，父提交为 v2.3.0。真实五生态 ZIP 走通 ASGI、资源 API、依赖证据、正式 Assessment 与 Report V2 1.1 HTML/JSON。专项覆盖三组同目录唯一精确冲突、Go 历史多版本和 Cargo 范围的拒绝误报，以及 Cargo/Maven 根包的保守 `UNKNOWN` 和 Copyleft `SPDX_TEXT_CONFLICT`。相关验收产生 0 条 `SUPPORT`，v4 AI 的适用范围仍为 npm/PyPI。

| 门禁 | 通过／总数 |
| --- | ---: |
| 九组离线回归 | 1062/1062 |
| TASK52/52B Python 专项 | 70/70 |
| Node 部署配置 | 4/4 |
| 原生隔离 `openguard.py self-test` | 37/37 |
| 旧版 AI 补充契约 | 154/154 |
| 新增 Python 多生态专项，其中真实端到端 5 项 | 90/90 |
| 新增前端 Node 解码 | 4/4 |
| **合计** | **1421/1421** |

最终门禁失败、错误、跳过、IP/DNS 拒绝及模型调用均为 0。自检退出 0，62 次 HTTP 交互使用同一个临时回环端口，隔离服务已退出。前端类型检查与离线 Vite 单独验证，核对 8 份 `web/` 产物共 1,258,703 字节，超过 500 kB 的 chunk 告警为 0。包外 `output/releases/v2.4-task54/TASK54_RECEIPT.md` 的 SHA-256 为 `3421db7909bb3e32aa1c95668147d56fa11ee1fcfc9def1f9c6d3a84038afc1c`。同目录的 `logs/task54-vite-web-parity.json` SHA-256 为 `28ac6a3fc7e2bc5d4a58408656ecb9128874bccda68c7fbca655bf800837f315`。逐文件摘要见 [RESOURCE_USAGE.md](RESOURCE_USAGE.md)。

## TASK54B CI 接入的本机复验

提交 `b0842bc8a37fe48f69029262e19e43df2fcd2519` 将新增 Python 和前端 Node 测试加入官方工作流。隔离副本使用工作流原命令与环境复验 Python 484/484。仅追加 JUnit 报告器的独立复跑同为 484/484，单独留证。固定 Node 前端 `pnpm test` 离线等价命令 206/206，新增 Node 多生态测试 4/4、Node 部署配置 4/4。包外 `output/releases/v2.4-task54b/TASK54B_RECEIPT.md` 的 SHA-256 为 `47cd81aa69543b02a88b3495fb7ea2161854afecf8e2f34eedc77afbf001715b`。

## v2.4.0 历史托管 OpenGuard CI

Run `45349197062` 的 `head_sha` 为 `b0842bc8a37fe48f69029262e19e43df2fcd2519`，状态 `completed / success`，四个作业实例全部通过。本轮离线引用 Antigravity 既有核对记录。 [Run 45349197062](https://github.com/mumingce-star/OpenGuard/actions/runs/45349197062)

| 实例 | 结论 | 证据 |
| --- | --- | --- |
| `cross-platform-python-and-selftest`，`ubuntu-latest` | 通过 | 运行总览及矩阵结论，现有记录未单列 Job ID |
| `cross-platform-python-and-selftest`，`macos-latest` | 通过 | [Job 138291097439](https://github.com/mumingce-star/OpenGuard/actions/runs/45349197062/job/138291097439) |
| `frontend-node-and-build` | 通过 | [Job 138291098070](https://github.com/mumingce-star/OpenGuard/actions/runs/45349197062/job/138291098070) |
| `docker-build-and-smoke` | 通过 | [Job 138291097841](https://github.com/mumingce-star/OpenGuard/actions/runs/45349197062/job/138291097841) |

工作流覆盖 Linux 和 macOS 的锁定 Python 环境与隔离自检、前端测试与 Vite，以及托管 Ubuntu 的 Docker 构建和容器冒烟。

## TASK55 洁净解压复验

五项冷验的范围为 902 份清单核对、`openguard.py check`、903 个外层成员及嵌套归档安全扫描、同字节隔离副本的原生回环自检，以及原解压树的离线门禁。现场测试口径为九组回归 1062、TASK52/52B Python 70、Node 部署配置 4、新增 Python 多生态 90、新增前端 Node 4 和原生自检 37，共 1267 项。旧版 AI 154 项沿用 TASK54 记录，单独归档。

最终 ZIP 身份、本轮各项实跑结论与门禁后 Git blob/模式及清单核验由包外的 `output/releases/v2.4.0/TASK55_RECEIPT.md` 绑定。TASK55 全程离线，托管 CI、Docker、Vite、Chrome 和 Ollama 不在现场复跑范围内。

## v2.3.0 历史产品基线的本机实测

| 门禁 | 通过／总数 |
| --- | ---: |
| 九组离线回归 | 1062/1062 |
| TASK52/52B Python 专项 | 70/70 |
| Node 部署配置 | 4/4 |
| 原生隔离 `openguard.py self-test` | 37/37 |
| **合计** | **1173/1173** |

失败、错误、跳过、IP/DNS 拒绝和模型调用均为 0。专项测试在真实 ASGI 网关验证容器内部与显式映射端口的回环访问，注册请求使用真实 CSRF token。原生自检退出码为 0，62 次 HTTP 交换均使用同一个临时回环端口，隔离服务已退出。

TASK52B 原始回执位于包外的 `output/releases/v2.3-task52b/TASK52B_RECEIPT.md`，SHA-256 为 `ea8ac3051a2db8a67c112ff53c96f3525cff33d3bc9c56dc63ca57d20459bb51`。同目录下 `logs/task52b-gate-summary-01.json` 的 SHA-256 为 `d89a297fe0dcb8e7e4aa94fe02c385a850ee3d2dfd0b2809903278cea6273bb4`。

## v2.3.0 历史托管 OpenGuard CI

第二次运行的 `head_sha` 为 `82446e1153941ea159489225fc6f5bdadbe1d8d7`，`completed / success`，四个作业实例全部通过。TASK53 引用了 Antigravity 已核对的官方运行记录及固定工作流断言。 [Run 45338507883](https://github.com/mumingce-star/OpenGuard/actions/runs/45338507883)

| 实例 | 结论 | 证据 |
| --- | --- | --- |
| `cross-platform-python-and-selftest`，`ubuntu-latest` | 通过 | 运行总览及矩阵结论，现有记录未单列 Job ID |
| `cross-platform-python-and-selftest`，`macos-latest` | 通过 | [Job 138256192580](https://github.com/mumingce-star/OpenGuard/actions/runs/45338507883/job/138256192580) |
| `frontend-node-and-build` | 通过 | [Job 138256192250](https://github.com/mumingce-star/OpenGuard/actions/runs/45338507883/job/138256192250) |
| `docker-build-and-smoke` | 通过 | [Job 138256192633](https://github.com/mumingce-star/OpenGuard/actions/runs/45338507883/job/138256192633) |

Docker 在 GitHub Actions 的 Ubuntu Runner 真实构建。成功步骤覆盖非 root UID 10001、`--network none` 容器内 `check` 和 `self-test`、宿主机回环端口 `127.0.0.1:18000` 的 `/healthz` 和 `/` 返回 200、`Host: evil.example:18000` 返回 403，以及 `docker stop` 后容器退出码为 0。依据为托管步骤结论和固定工作流的对应断言。

首跑在 `506f018` 暴露映射端口 403，`82446e1` 增加显式 `OPENGUARD_PUBLIC_PORT` 并保留第三方 Host 和 Origin 拒绝边界。 [首跑 45336145840](https://github.com/mumingce-star/OpenGuard/actions/runs/45336145840)

## TASK53 洁净解压复验

TASK53 对 893 个解压文件执行 892 份清单核对、启动检查及外层与嵌套归档扫描。原生回环自检使用同一解压树的隔离副本，1136 项离线测试从原解压树执行。最终 ZIP 身份、1173/1173 实跑结果及门禁后 Git blob 与清单校验见包外 `output/releases/v2.3.0/TASK53_RECEIPT.md`。

## TASK50 历史冻结产品树实测

| 门禁 | 通过／总数 |
| --- | ---: |
| `CORE_P4_PYTEST` | 324/324 |
| `TASK39_PYTEST` | 118/118 |
| `B58_PYTHON_TESTS` | 142/142 |
| `TASK41_PYTEST` | 12/12 |
| `TASK45_PYTHON_TESTS` | 92/92 |
| `CORE_AND_TASK45_NODE_TESTS` | 347/347 |
| `B58_MJS_TESTS` | 25/25（含 pnpm 5/5） |
| `TSC` | 1/1 |
| `LAUNCHER_CONFIG_CHECK` | 1/1 |
| **合计** | **1062/1062** |

九组门禁退出码均为 0，失败、错误、跳过和 IP/DNS 拒绝尝试均为 0。旧版 `action-plan/2` 补充核验为 154/154，单独计数。

原生隔离 `openguard.py self-test` 通过 37/37，退出码为 0，63 次 HTTP 交换均使用同一个临时回环端口，模型调用为 0，服务已退出。自检按 `openguard-material-claims/4` 契约检验补材前的 `UNKNOWN`、补材后的条件 `SUPPORT`、r1→r2 的影响集、历史 Result 的原字节以及评估包下载。v2.0.0 的 `/3` 断言已在当前产品树改为 v4 契约检查。

离线 Vite 构建及成品核验为 1/1。历史 8 份 `web/` 产物共 1,258,482 字节，构建产物与当时的冻结树逐字节一致。最大 JS 为 290,212 字节，超过 500 kB 的 chunk 告警为 0。

TASK50 总验收为 1100/1100，即九组门禁 1062 项、原生自检 37 项和离线 Vite 1 项。包外原始回执位于 `output/releases/v2.2-task50/TASK50_RECEIPT.md`，SHA-256 为 `cc9545e893dd57dbedbe3f444437bcbd2527becba4a8e506bd1243d64d11f458`。同目录的 `logs/gate-02-results.json` 和 `junit/gate-02/` 记录逐组结果。

## TASK51 洁净解压复验

TASK51 在 v2.2.0 里程碑使用 887 个跟踪文件构建确定性 ZIP，验证 886 份清单记录并完成 `openguard.py check` 和归档扫描。原生隔离自检 37 项与九组离线门禁 1062 项共通过 1099/1099。复验后重新对照包内 887 个文件的提交字节及 886 份清单记录。

最终 ZIP 身份、TASK51 冷验和日志摘要见包外的 `output/releases/v2.2.0/TASK51_RECEIPT.md`。1100/1100 来自 TASK50 独立验收。

## 历史验证

### TASK46 统一离线门禁与 TASK48 v2.0.0 冷验

| 门禁 | 通过／总数 |
| --- | ---: |
| `CORE_P4_PYTEST` | 278/278 |
| `TASK39_PYTEST` | 86/86 |
| `B58_PYTHON_TESTS` | 142/142 |
| `TASK41_PYTEST` | 12/12 |
| `TASK45_PYTHON_TESTS` | 76/76 |
| `CORE_AND_TASK45_NODE_TESTS` | 319/319 |
| `B58_MJS_TESTS` | 25/25（含 pnpm 5/5） |
| `TSC` | 1/1 |
| `LAUNCHER_CONFIG_CHECK` | 1/1 |
| **合计** | **940/940** |

上述 TASK46 门禁为 0 FAIL、0 ERROR、0 SKIP。构建与门禁的 IP/DNS 守卫记录均为 0。离线构建退出码为 0，8 份 Web 产物经逐字节校验，超过 500 kB 的 chunk 告警为 0。原始回执和 JUnit 位于包外目录 `output/competition/task46-unified-remediation/`。

TASK48 使用 880 个跟踪文件生成 v2.0.0 包，在洁净解压树核验 879 份清单及 `openguard.py check`，九组复验为 940/940。旧版包的 `self-test` 含 `material-claims/3` 断言，TASK48 当时记录为 `NOT_RUN`。原始结果见 `output/releases/v2.0.0/TASK48_RECEIPT.md`。

### TASK46 Chrome 端到端

Chrome `158.0.8127.36` 与 Playwright `1.62.1` 在独立本机 `TEST_ONLY` 环境中通过 **17/17**。四个 TEST_ONLY ZIP 实际上传扫描，覆盖 MIT 主样本的依赖证据和版本冲突、正式 Assessment、P2 r1→r2、历史 r1 固定、评估包下载及 Report V2 双版本归档。Apache-2.0、ISC 和 SPDX `-or-later` 的相关界面提示亦已验证。

记录 339 次页面请求，其中 225 次 API 请求，338 次 2xx，1 次登录会话读取未捕获响应码。观测到 0 次 4xx、0 次 5xx、0 次控制台错误、0 次外部 HTTP、0 次模型调用。Chrome 自身发出的 6 次后台 CONNECT 被回环代理拒绝，3 次非回环 IPv6 UDP 探测失败并发送 0 字节。12 张截图留在 TASK46 外部证据目录。

### TASK47B 独立 Holdout

TASK47B 在历史冻结基线 `a9081dfbf900b7a901120e611603fed5f441fbd9` 上通过 **57/57**，严重安全错误为 0。两份 npm ZIP 样本与其余单列核验共同组成 57 项。

| 分区 | 结果 |
| --- | --- |
| 主张 | 12/12。`tinyglobby@0.2.17` 的 MIT r1 三项 `UNKNOWN`，r2 三项条件 `SUPPORT`，核对 5 个原文条款区间。`lightningcss@1.32.0` 的 MPL-2.0 两版共六项 `UNKNOWN`，均有弱 Copyleft 提示。 |
| 依赖证据与报告 | 依赖证据 3/3。Report V2 1.0/1.1 共 4/4，核验同一扫描和正式 Assessment 绑定、原字节与不可变重读。 |
| 双向许可反例 | 6/6。已识别的 MIT 原文与 MPL-2.0 声明冲突得到 `SPDX_TEXT_CONFLICT`。当时的解析器尚不能识别 MPL 原文，反向保守返回 `UNKNOWN`。 |
| 安全回归 | P6 永久安全反例 10/10，补充控制 19/19。 |
| BSD-2 独立附加项 | `Pygments@2.21.0` 的真实 BSD-2-Clause 原文 3/3，位于 `APPENDIX_TEXT_ONLY`，独立于主 Holdout 分母。 |

主 Holdout 条件支持精确率和覆盖率均为 3/3，保守漏报 0。全部主张中获条件支持的比例为 3/12。进程内 ASGI 记录 87 次 HTTP 交换，0 次 4xx/5xx，IP/DNS 外联尝试和真实模型调用均为 0。原始证据在 `output/competition/task47b-v2-holdout-benchmark/`。

### 历史 P6 基准

TASK41 在父提交 `ab2c1256c4a2efb8714cc90b9f39eda0fc5fc224` 上记录 21 个 ASGI 场景、48 条去重主张、535 次交换（含重复测量）和 10/10 条永久安全负例。基准清单、执行器与报告进入 `1f4dc46aab5c494be71c518fe869787a24f679ba`。主张中观察到严重安全错误 0/48。开发集精确标签匹配 29/36，独立 Holdout 9/12，条件建议分别为 7/7 和 0/0（未产出 `SUPPORT`，精确率未定义）。两组共 10 条保守漏判，标注状态为 `SINGLE_ANNOTATOR_FROZEN_PENDING_SECOND_HUMAN_REVIEW`。历史离线门禁为 744/744，原证据与标签边界见 [P6 实测报告](application/benchmarks/P6_BENCHMARK_REPORT.md)。

## 固定样例合规例外

Owner 仅批准固定 `samples/http-server.bundle` 内的下列六个台账项，外层包及其他嵌套内容继续适用禁入扫描。Bundle SHA-256 `b4d28764503ce135702d948878d8604495fd0addf38c7a070892e93d038c714b`。两份 PEM 是上游公开单元测试夹具，均非真实私有凭据。另四份为同一 MIT 上游快照公开示例及文档图片，未发现独立排除声明。例外绑定来源、精确相对路径与文件 SHA-256。

| 上游快照 | 包内精确路径 | SHA-256 | 用途 |
|---|---|---|---|
| `http-party/http-server@0d3b7bb5b6e8a59fd450ae2dca65870009cfcd8b` | `test/fixtures/https/agent2-cert.pem` | `86cb2e5062f9c132ba293ba1900b6499b92970126651ce78132a2f7dec5667de` | 上游公开 TLS 单元测试证书 |
| `http-party/http-server@0d3b7bb5b6e8a59fd450ae2dca65870009cfcd8b` | `test/fixtures/https/agent2-key.pem` | `1e67ba403f19109a90f974c5a2f2e7513dfe07bca6d899374afd651952a010f8` | 上游公开 TLS 单元测试私钥 |
| `http-party/http-server@0d3b7bb5b6e8a59fd450ae2dca65870009cfcd8b` | `public/img/turtle.png` | `acadc81bf0ca74b9731eee589496134e19f55460aa984a0ed50e990a944c5466` | 上游公开演示图片 |
| `http-party/http-server@0d3b7bb5b6e8a59fd450ae2dca65870009cfcd8b` | `screenshots/directory.png` | `4a7b4358768f90d30eca5273cd4c21def025518535eb743164a85d178b63e0a3` | 上游公开文档截图 |
| `http-party/http-server@0d3b7bb5b6e8a59fd450ae2dca65870009cfcd8b` | `screenshots/public.png` | `4c3aa1b068e8ada2975250cb752182032513f9d7bbbd3c6b1f852cc7cb8f196a` | 上游公开文档截图 |
| `http-party/http-server@0d3b7bb5b6e8a59fd450ae2dca65870009cfcd8b` | `screenshots/start.png` | `f2408298ef05e3eb8d60589234576ceabf92ed6d0fab71b5badc90c804ef3ad0` | 上游公开文档截图 |

## 尚未覆盖的范围

- TASK69B 已完成固定本机 Ollama 0.33.3 与 qwen3:4b-instruct-2507-q4_K_M 对 22 个开发病例的隔离受控对比，原始结果见 `output/releases/v2.9-task69b/`。15 个留出病例的真机消融和 AI 暂定金标的人工双盲复核待完成。
- 生产工作台交互式 P2 AI 点击链及其 `action-plan/3` 对比、跨硬件与跨模型尺寸复测、WSL2 首次安装尚待实测。历史 TEST_ONLY 模型记录为 `output/competition/qwen3-workbench-recovery-01/evidence/FINAL_RUNTIME_RECEIPT.json`，SHA-256 为 `a888ac1284d3ecb244a0abb714541b53a95953471d0fe6570b954229262e2893`。
- 历史 `P2_V11_8_HARNESS=NOT_RUN (HISTORICAL BLOCKED)` 仍单独列示。最新实机 Chrome 提交边界见上文 TASK65 与 TASK70 章节。
- TASK74B 真机实测覆盖五生态 22 个 AI 暂标开发病例，44 次真实生成，A2 22/22 首轮采纳。独立 holdout 真机跑批、人工双盲标定与生产验收仍待验证。包外原件见 `output/releases/v2.10-task74b/`。
- v2.10.0 的 TASK73、TASK73B 与 TASK74 已重构前端并重建 `web/`（8 文件、1,311,802 B，tree `6311b972c6533af42a9a67c443771ba4c006a6dc`）。新版 `web/` 尚未重跑实机 Chrome E2E。最新实机 Chrome 12/12 属于历史基线 `43b09a76`。
