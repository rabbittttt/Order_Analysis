# AI 维护指南

## 先看这里

这个项目只有三层，不要再拆层：

1. `core/`：Excel 读取、主体识别、通用组件数据结构、输出与校验。
2. `modules/`：一个业务标签一个文件，看板口径和排布都在这里。
3. `templates/`：页面外壳、样式和通用组件渲染。

`main.py` 只编排订单分析生成流程，`config.json` 放标签顺序和显示名称。`main.py --static` 复用同一业务计算，调用离线渲染器生成单文件 HTML；默认动态模式及自动同步不变。静态生成不得发布或覆盖 runtime 的入口和当前批次。静态网页默认写入订单项目的 `output_file/`，动态批次写入工作台数据的 `database/orderiq/runtime/`。修改界面时，用 main.py --ui-only（离线版加 --static）重新渲染现有数据。网页和资源拼装逻辑放在 core/web_shell.py，业务快照打包与发布放在 core/renderer.py。

## 常见修改

- 改某个看板：只改对应的 `modules/*.py`。
- 调整颜色、密度、布局：改 `templates/dashboard.css`。
- 新增一种已有组件组合：新建一个 `modules/*.py`，然后加到 `modules/registry.py` 和 `config.json`。
- 新增一种全新图形：先在业务模块输出新 `kind`，再在 `templates/dashboard.js` 增加一个同名渲染函数。
- 新增品牌或代际：不改代码，Sheet 名前缀符合现有命名即可。

## 模块契约

每个模块实现：

```python
class XxxModule:
    id = "unique_id"
    label = "页面标签"

    def build(self, store, subject):
        # 有数据返回 Dashboard，无数据返回 None。
        ...
```

返回 `None` 时顶部标签自动置灰。不要在页面中写死品牌、代际或周期。

## 业务约束

- 销量预测已迁至同级独立项目。订单入口仅构建订单模块，不注册销量预测、不刷新预测汇总、不输出预测 HTML 或 forecast_assets。两边使用独立文件，禁止跨项目 import、软链接或代码自动同步。
- 预测专属模块、工具、计算脚本、模板分支和回归测试已从本仓库移除，不保留停用副本。公共阶段身份读取仍用于小订、首销实际节奏；不得因整理表同时供预测使用而删除订单仍依赖的读取逻辑。
- 本仓库仅维护订单分析。旧 `销量规律/` 目录及其专属日历、测试引用已移除；维护和 Git 发布范围均为订单分析项目根目录的 Git 仓库。
- `core/order_source.py` 按 `ORDER_SOURCE_MODE` 选择订单结果。静态和动态生成都从 `core/data_paths.order_workbooks` 取路径。不要用输入目录拼接文件名。默认 auto，逐份优先读契约 2.0（缺库或未发布某报表时才使用对应 Excel，库异常不回退）；仅接收契约 2.0，使用 PublishedReport 固定版本并经 core/order_reports.py 和 core/report_views.py 只读查询。后台快照只复制实际文件，发布报表读取前后核对版本，不允许在处理中途重新选源。详见 README.md。
- 输入由 `core/data_paths.py` 默认选择 `../工作台数据/shared/订单汇总`；`--input`、`ORDER_DASHBOARD_INPUT` 可明确指定目录，显式 `SHARED_DATA_ROOT` 仍支持。缺失时不回退项目旧副本。后台每 60 秒检查，首次无已发布批次（冷启动）时立即计算，已有批次后九类报表中任一份的 Excel 修改时间、库内文件版本或小订首销发布修订变化，再确认稳定 60 秒后由独立进程计算，前台每 15 秒同步版本；详见 SERVER.md。共享输入只读。动态命令行和同步任务使用 publish_only=True，在 runtime/.cache/excel 按文件内容复用解析结果。修改工作簿解析语义或缓存格式时需递增 core/excel.py 的 _DATA_CACHE_VERSION。
- 共享订单输入的阶段身份从 `database/vehicle-config/campaigns/campaigns.sqlite3` 只读当前已发布版本，首次使用须先发布。生成期间固定同一版本，自动批次复制该版本为“小订首销发布.json”。`VEHICLE_CONFIG_CAMPAIGN_SNAPSHOT` 可显式指定 JSON，`VEHICLE_CONFIG_CAMPAIGN_DB` 可指定车型配置数据库。自定义订单目录支持其本地固定版或历史整理表。`鸿蒙智行销量数据汇总` 仅作为只读底表供底表中心查询和下载：`auto`/`database` 模式下优先只读 `database/forecast/sales-summary.sqlite3`（可用 `FORECAST_SUMMARY_DB` 覆盖），缺库（仅 `auto`）或 `excel` 模式下回退读 `鸿蒙智行销量数据汇总.xlsx`。

- 集团固定为“鸿蒙智行”，品牌和代际动态识别。
- 代际名含 ASCII `&` 即视为汇总代际，如 `问界 M9&M9U 2026款`，无需“汇总”后缀；兼容旧“总计/汇总/合计”名称。品牌和集团按明细代际统计时必须排除此类代际，避免重复计数。保持 Excel 内 Sheet、图表数据及相关映射的主体名称一致。
- 主体类型不同，可用看板可以不同；不要强行补齐空看板。
- 订单总览的留存大定、交车锁单、小订趋势分别优先读取该主体、该粒度的明细 Sheet。仅当对应明细 Sheet 不存在时才读取同主体、同粒度的图表块。明细缺值依原规则补零。订单总览不展示留存小订趋势（含净小订），仅有小订总数时保留小订趋势。小订不改变大定与锁单的共同周期、核心指标和经营摘要。
- SKU、首销节奏、小订退订主要按单代际展示；如未来新增专门汇总 Sheet，按 Sheet 实际主体展示。
- 不添加“数据覆盖情况”、筛选区“数据口径”或自动管理建议。
- 底表统一在“底表中心”查看；看板来源抽屉只负责跳转定位，底表中心负责搜索与 CSV 导出。底表文件名、Sheet 名、列名和单元格保留原文，搜索、列筛选和导出使用相同文本。“净大定”改称“留存大定”仅适用于业务看板。
- 原始数值、百分数和日期的显示必须读取单元格 `number_format`，不要在底表渲染中写死小数位或日期格式。
- SKU 的 TOP200 周度累计锁单占比、配置组合热力图保留全部历史列，首次显示时滚动到最右侧；切换组合后保留用户已拖动的位置。热力图本身负责横、竖滚动，横向滚动条始终位于卡片可见内容底部，不能放到200行之后再由外层裁切。主销 SKU 排行分列展示原表的版本中文名称、外饰、内饰和轮毂套件。
- 底表中心“导出当前数据”由后台导出当前筛选的全部 CSV；“导出整个 Excel”下载当前页面所属批次的原始 XLSX，保留全部 Sheet、格式和公式。默认动态生成按 Sheet 直接写入当前批次，有原始 XLSX 时复制原文件。新库只保留逻辑底表，按请求从已发布快照生成下载。离线 HTML、完整的 build() 返回值和启用的构建清单继续使用嵌入式 raw_blocks。动态运行、外置数据和发布契约见 SERVER.md。

## 修改后必做

内网从 GitHub 远端 `github` 的 `main` 分支下载或拉取代码。用户要求每次修改验证通过后自动提交并同步到 `github/main`，无需再次询问；若使用独立开发分支，交付前必须将本次已验证改动合入 `main` 并推送。保留无关修改，不强推或改写已有历史，并核对远端 `main` 已包含本次提交。

所有 Git 网络操作（包括 fetch、pull、push、ls-remote）必须使用与 Codex 软件当前连接相同的代理。执行前核对有效代理；代理不可用时停止并报告，禁止清空代理、通过 NO_PROXY 绕过或回退直连。本地 commit 不需要联网；代理地址按当前运行环境配置，不在共享代码中写死。

requirements.txt 列出服务运行依赖。下面额外安装的 httpx2 供 Starlette 的 TestClient 运行接口测试。

```powershell
..\.venv\Scripts\python.exe -m pip install -r requirements.txt "httpx2>=2,<3"
..\.venv\Scripts\python.exe -m compileall core modules main.py server.py package_release.py
node --check templates\dashboard.js
..\.venv\Scripts\python.exe main.py --check --no-open
..\.venv\Scripts\python.exe -m unittest discover -s tests
```

检查本次 `generate_html_YYYYMMDD_HHMMSS.log` 中没有异常，并在浏览器测试主体切换、标签置灰、日/周/月和底表搜索。

## 故障与交付定位

生成时间可打开本页刷新诊断。服务与文件对照见 SERVER.md。推送后运行仓库根的「交付回执.ps1」并在交付消息中引用结果，读取本地与远端提交、指定服务的运行指纹和批次。
共享业务规则已迁至 `工作台数据/database/vehicle-config/rules/rules.sqlite3`（原 `config/shared_config.py` 已退出使用）。车型配置维护该规则库，SOP v2 发布从 `锁单选配比例` / `order-preprocess.sqlite3` 读取汇总主体，`SOP_VEHICLE_RULES_DB` 仅保留用于 SOP 旧快照回退。

阅读热点按问题定位：Excel 合并查 core/excel.py 的 merge_source_sheets，源表格式查 core/excel_format.py 的 format_excel_cell；底表交互查 dashboard.js 的 renderRaw，批次切换查 synchronizeDataset。大体积离线 HTML 在浏览器中打开。

在项目根目录运行 `node tests/ui_ux_audit.cjs` 和 `node tests/ui_module_audit.cjs`，默认检查现有静态网页，结果写入本机 `audit/界面验收/`。检查尚未生成的界面改动时，先运行 `node tests/ui_ux_audit.cjs --build-only` 复用静态数据生成预览，再把环境变量 `ORDER_TEST_HTML` 设为输出的预览路径并运行检查。

CI 用固定样例验证桌面与手机的刷新、趋势图及键盘操作。手动复核外观时，在项目根目录运行 `node tests/ui_visual_regression.cjs --baseline-ref <基准提交> --output-dir <临时目录>`。
