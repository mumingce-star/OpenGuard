# OpenGuard v3.6.0 资源与第三方归属

工程基线为 `d6f46b8346718d5b3a2d02a2270eaa8a2ca431f6`。在 v3.5.0 基础上新增确定性合规分发归档包（CLI `bundle` + Web `/distribution-bundle` + 报告页集成）、多项目组合合规治理（CLI `portfolio` + Web `/portfolio/*` + `/app/portfolio` 独立工作台），并按授权升级构建/测试期依赖（`pytest 9.0.3`、`vite 8.4.6`、`source-map-js 1.3.0`）清零全部 9 条构建/测试期 Dependabot 告警；新增第三方运行时依赖为 0，剩余 `59/59` 核心受保护文件逐字节不变，官方 CI（Run `51802781321` Attempt 2）4/4 通过。 [Git 树摘要](VERSION.json) · [文件摘要](FILE_HASHES.json)

## 自有代码及第三方组件

- OpenGuard 自有代码采用 [Apache-2.0](LICENSE)。历史 UI 贡献和许可说明见 [THIRD_PARTY_UI.md](application/frontend/THIRD_PARTY_UI.md)。现用首页由代码绘制。旧界面视频、海报和独立字体文件不在本包。
- 后端使用 [27 项精确依赖](deployment/requirements.lock)，含 FastAPI、Starlette、Pydantic、Uvicorn、httpx2 与测试工具。包内提供锁文件，Python 解释器、虚拟环境、wheelhouse 及操作系统工具由使用者准备。本次离线复验复用固定 CPython 3.12 venv。v2.5 的无头离线 CLI、v2.6 的许可证兼容矩阵引擎、v2.6.1 审计加固及 v2.7.0 组织策略与豁免治理均使用标准库与既有锁定依赖。策略验证复用 `jsonschema` 和 `pydantic`，账户存储使用标准库 SQLite。v2.8.0 的 Report V2 1.2 和 SARIF 导出复用同一组锁定依赖，新增第三方依赖为 0。
- 预构建页面包含 React `19.2.8`、ReactDOM `19.2.8`、scheduler `0.27.0`（MIT）及 Tailwind CSS `4.3.3`（MIT）。圆形玻璃按钮改编自 cssbuttons-io / massive-mayfly-74（MIT）。署名及许可证见 [web/third-party-licenses.txt](web/third-party-licenses.txt)、[THIRD_PARTY_LICENSES/](THIRD_PARTY_LICENSES/) 和 [按钮许可](application/frontend/UIVERSE_CSSBUTTONS_IO_LICENSE.txt)。
- 前端完整版本见 [pnpm-lock.yaml](application/frontend/pnpm-lock.yaml)。Vite `8.4.6`（MIT）、source-map-js `1.3.0`（BSD-3-Clause）、TypeScript `5.9.2`（Apache-2.0）用于构建或类型检查，所附上游许可证位于 `THIRD_PARTY_LICENSES/`。运行包包含预构建页面。Node `v26.13.1`、同锁依赖缓存和用于 pnpm 锁测试的 `yaml@2.9.0` 只作为包外离线复验输入。
- 外部 ScanCode 与 Syft 适配代码保留，交付启动配置关闭外部扫描器，这些工具未随包分发。P6 基准样本来源及许可声明见 [冻结清单](application/benchmarks/p6_benchmark_manifest.json)。

## 容器构建依赖

[Dockerfile](Dockerfile) 使用官方 `python:3.12-slim` 基础镜像，从 Debian 软件源安装 `git`，并将锁定的 Python 依赖安装到 `/opt/openguard-venv`。[docker-compose.yml](docker-compose.yml) 声明回环端口映射和独立运行数据卷，[.dockerignore](.dockerignore) 限定镜像构建输入。发布 ZIP 提供构建配置和应用文件，容器镜像由用户或 CI 构建，wheelhouse 由使用者单独准备。

## Web 产物清单

八份 Web 文件共 1,503,502 B，Git tree 为 `ba8fcf4d321db9b4ef9bd07a77b84a8f5d215d6a`。离线复验使用 `vite build` 连续两次构建，八件产物逐字节一致。终版以 Playwright Core 1.62.1 和 Google Chrome 159.0.8154.113 完成隔离导航（9/9，16 项入口）与 1440×900 / 320×900 双视口全视图实测（10/10，含空账号 0 项目与真实分发包下载校验）。

| 包内路径 | 字节 | SHA-256 |
| --- | ---: | --- |
| `web/about.html` | 898 | `984342b7d451079656d1eff283e1391d5b7e7b8f14bb4e27fa220ceb72397da1` |
| `web/assets/main-B3MDP_W2.css` | 557,545 | `13c2e030cb33e0dcb58820f3898a231c1fec196af7c03ca291ffb6f0487b26e2` |
| `web/assets/main-gZPLA4hI.js` | 542,749 | `839c4d535e7b072027d8a8b170be8907a2b872d8060a0fa2dedcdab5ae832ade` |
| `web/assets/p2-workbench-BpK-WfaC.css` | 50,269 | `52f626427defd032001820ea6a4b656cd2d263f713e75a45b9e02ffb8154edb2` |
| `web/assets/p2-workbench-u-Ze9fJ2.js` | 157,010 | `659441d5f706d91eefd4682adcf7d82338f04615f867569708b8cfb14018568b` |
| `web/assets/react-runtime-BQCbzuhv.js` | 188,339 | `04e1f072c56a008c7cb90125ae935b60623b8ed19357ae6c05eea578ef6f0948` |
| `web/index.html` | 898 | `984342b7d451079656d1eff283e1391d5b7e7b8f14bb4e27fa220ceb72397da1` |
| `web/third-party-licenses.txt` | 5,794 | `6bace3f1e7ccee1144b6a3ff4a8ac947c5a9afb00f1419b2f406843a21139d53` |

## 归档契约

新增 `application/schemas/p1/report-v2-snapshot-v1.2.schema.json`（4,551 B，SHA-256 `b5f764105e73ef92f9ca04d776ec4f6c741ab00ec20fb2e0ef41bd17628fa93d`），描述 1.2 归档的依赖证据和治理快照章节。1.0 与 1.1 沿用各自原 schema。

## 冻结锁文件、许可规则及基准

| 包内路径 | SHA-256 |
| --- | --- |
| `application/frontend/pnpm-lock.yaml` | `68abd0790d83455686f5ed7e7fbe10cf498caa3d2e3662821816c00b89912534` |
| `deployment/requirements.lock` | `26fb50b26c2e1bef14604a16641e4eb01dc1b92792823682d05bd89127c774f8` |
| `application/rules/license-obligations.yaml` | `e859ed1ad35b08f7c84eda5937ff5759cd1e9165d5447241067153e6d13c1b4a` |
| `application/benchmarks/p6_benchmark_manifest.json` | `622389e049a110e3235b7080582f9a770cdbcaf0ca5d339899003336af2a489e` |

## OpenGuard-Bench v2 契约与语料

基准使用标准库和已锁定的 `jsonschema` 等依赖，v2.9.0 新增第三方依赖为 0。基准运行时从本地校验以下两个固定输入。

| 文件 | 字节 | SHA-256 |
| --- | ---: | --- |
| `application/schemas/bench/v2/manifest.schema.json` | 18,786 | `3d41ddfa6bbdd3400df9e53f31ddac3a5f36f65dabc26e32904840e930a719f2` |
| `application/benchmarks/bench_v2/manifest.json` | 36,530 | `e87c2b6c329cb91b7142a5eea598c1a7975aaafd3adb507346bb145314f06428` |

`application/benchmarks/bench_v2/corpus/` 中的 41 份只读 JSON 描述各病例的扫描材料和来源。`artifacts/license-texts.json` 保存原文索引，`matching-policy.json` 给出匹配口径，`gold.json` 与 `review.json` 分别记录暂定真值和复核状态。具体来源、分发范围和 SHA-256 以评测清单为准。开发集的 AI 标签仍待人工独立复核。

### 工作台实证快照

[封存实证快照](application/benchmarks/verified_evidence_summary.json) 为 5,158 B，SHA-256 `263bcc784b237c50f739589e7ed5fe86a0e6dd9c96badea116ab11bbd5ec7750`。该文件只读提供既往基准、模型消融和浏览器实测，当前冻结门禁只用确定性替身。本轮保留原考卷、分割标签、义务规则及清单摘要。

## Copyleft 全文测试夹具

TASK49 离线识别测试夹具仅收录下列六份逐字许可证原文及其元数据。MPL 原件取自固定的 `lightningcss@1.32.0` 发行物，GNU 原文取自本机第三方许可副本。运行时识别使用原文指纹和条款定位规则。夹具 SHA-256 为 `4d7030e0fb19c5d580acf821f8e9ee85e207987cd4871f4c04747d01bf08ba80`。 [task49-copyleft-licenses.json](application/tests/fixtures/task49-copyleft-licenses.json)

| 许可证族 | 原文副本 | 字节 | 原文 SHA-256 |
| --- | --- | ---: | --- |
| MPL-2.0 | `lightningcss@1.32.0/LICENSE` | 15,648 | `5eba353fe5076ac3432177f8ab1cf75e3afcd0584251e37c3bfead5f447d040e` |
| GPL-2.0 | `frei0r/COPYING.GPL-2.0` | 18,002 | `231f7edcc7352d7734a96eef0b8030f77982678c516876fcb81e25b32d68564c` |
| GPL-3.0 | `frei0r/COPYING.GPL-3.0` | 35,147 | `8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903` |
| LGPL-2.1 | `frei0r/COPYING.LGPL-2.1` | 26,521 | `592987e8510228d546540b84a22444bde98e48d03078d3b2eefcd889bec5ce8c` |
| LGPL-3.0 | `frei0r/COPYING.LGPL-3.0` | 7,651 | `da7eabb7bafdf7d3ae5e9f223aa5bdc1eece45ac569dc21b3b037520b4464768` |
| AGPL-3.0 | `synthsod/LICENSE` | 34,523 | `8486a10c4393cee1c25392769ddd3b2d6c242d6ec7928e1414efff7dfb2f07ef` |

## 内置离线样例

- `is-number@7.0.0`（MIT）为固定 ZIP 演示主线。输入 `samples/is-number-7.0.0-derived.zip` 从 npm 发行物派生。材料原文见 `samples/is-number-LICENSE.txt`，测试用归档、profile 和 metadata 位于 `application/tests/fixtures/task33/is-number-7.0.0/`。两份派生 ZIP 和一份 TGZ 各含四个普通源文件。样例支持条件来自精确材料、对象和版本绑定，适用性仍须核对。
- `http-server@14.1.2`（MIT）为固定 Git 离线兼容样例。上游为 `http-party/http-server`，固定提交 `0d3b7bb5b6e8a59fd450ae2dca65870009cfcd8b`。随包 `samples/http-server.bundle` 为 462,976 字节，SHA-256 `b4d28764503ce135702d948878d8604495fd0addf38c7a070892e93d038c714b`。伴随 `samples/http-server-LICENSE.txt` SHA-256 `accfc4d5a588384b29c4817392854afb8f319b4568359ca8d063df8a9bc396b6`。启动检查核对此两份原件。

### 固定 Git 样例的六项嵌套例外

Owner 仅批准下表六项继续作为上述固定上游 bundle 的嵌套内容。相对路径与 SHA-256 均须匹配。PEM 是上游测试使用的公开配对材料，只用于识别样例原件，在本项目运行及演示中不得用作身份材料。PNG 属上游样例与文档，离线依据为上游仓库的 MIT 声明、原始 README 与样例代码。个别图片无单独创作者授权记录，进一步公开传播仍需 Owner 审视该边界。

| bundle 内原始路径 | 归属与类别 | 字节数 | SHA-256 |
|---|---|---:|---|
| `test/fixtures/https/agent2-cert.pem` | 公开上游 TLS 测试证书 | 1493 | `86cb2e5062f9c132ba293ba1900b6499b92970126651ce78132a2f7dec5667de` |
| `test/fixtures/https/agent2-key.pem` | 公开上游 TLS 测试私钥 | 1679 | `1e67ba403f19109a90f974c5a2f2e7513dfe07bca6d899374afd651952a010f8` |
| `public/img/turtle.png` | 上游样例 PNG | 55202 | `acadc81bf0ca74b9731eee589496134e19f55460aa984a0ed50e990a944c5466` |
| `screenshots/directory.png` | 上游文档截图 PNG | 7171 | `4a7b4358768f90d30eca5273cd4c21def025518535eb743164a85d178b63e0a3` |
| `screenshots/public.png` | 上游文档截图 PNG | 62498 | `4c3aa1b068e8ada2975250cb752182032513f9d7bbbd3c6b1f852cc7cb8f196a` |
| `screenshots/start.png` | 上游文档截图 PNG | 98522 | `f2408298ef05e3eb8d60589234576ceabf92ed6d0fab71b5badc90c804ef3ad0` |

## 许可义务规则

[义务规则文件](application/rules/license-obligations.yaml)的规则集为 `2026.12.1`，共 40 条规则，SHA-256 为 `e859ed1ad35b08f7c84eda5937ff5759cd1e9165d5447241067153e6d13c1b4a`。


独立 AI 许可规则文件 [ai-asset-licenses.yaml](application/rules/ai-asset-licenses.yaml) 为 30,717 B。规则版本 `2026.12.08-ai.1`，20 项许可与七维条款。文件 SHA-256 `7255c63463043613a5ff782e34d01ea0b5aa717f38bbe78d92ab52cd9118c765`，规范规则数组 SHA-256 `447626c7a49341f3a16c4d8562f967287eed233f9abafdfbf06bd29df801d317`。规则解析沿用现有锁定依赖与标准库。

独立容器合规规则文件 [container-compliance-rules.yaml](application/rules/container-compliance-rules.yaml) 为 17,253 B。规则版本 `2026.12.22-container.1`，包含 13 组官方基础镜像家族与 13 项高关注系统软件包提醒。文件 SHA-256 `6697f8a3b50012ae3e4196a5518a76a76f3b8ddd4f0efd6ffd71290f97fd8327`，规范规则数组 SHA-256 `c15e8d8e721ad12d7989b4df87ed2b0ec1fe788e124acb455f25cbb927b00e3f`。规则解析沿用标准库，零新增第三方依赖。

## DevOps 接入与本地状态

`action.yml` 是可复用 Composite GitHub Action，`deployment/action_runner.py` 提供单次离线扫描，`deployment/examples/openguard-pr-gate.yml` 提供下游示例。运行所需第三方依赖仍由既有锁文件约束。

`notice_source_zero_candidates` 是账户私有 SQLite 表，用于绑定同一扫描输入和库存的可信零候选证明。它不随 ZIP 发布，缺少证据时治理报告维持 HTTP 503。TASK80B2 的 Chrome、Ollama 真机日志与截图为包外实证。

## 固定可选模型与数据边界

固定可选模型为 Ollama `0.33.3` 与 `qwen3:4b-instruct-2507-q4_K_M`。manifest digest 为 `0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0`，权重不入包。用户可在本机自备该身份的模型，相关生成请求须明确发起。本轮离线启动、扫描、评估及 v3.6.0 冻结冷验调用模型 0 次。TASK74B 包外真机复消融在固定本机身份下完成 44 次真实生成，22 个开发例的 A2 全部首次采纳。原件位于 `output/releases/v2.10-task74b/ablation_live/ablation.json`，未随包分发。TASK69B 已在隔离环境使用该固定身份完成 22 个开发病例的真机消融，41 次真实生成均记录在包外 `output/releases/v2.9-task69b/`。TASK50 的结构化输出门禁使用确定性替身。

ZIP 仅包含清单绑定的跟踪文件与清单本身。Git 管理目录、依赖缓存、个人运行数据、账号数据库、私有日志、模型权重及旧界面媒体均排除。测试源码里的合成路径和密钥格式只用于验证拒收。Chrome 截图、评测原始交换、测试记录和临时数据均位于包外。
