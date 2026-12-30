# 订单看板动态服务

动态运行与批注统一存放在同级 `工作台数据/database/orderiq/`；可通过 `PLANHUB_DATA_ROOT` 覆盖根目录，相对值按订单项目根解析。静态导出仍可选择输出文件。发布版使用包外 `planhub-runtime/database/orderiq/`。从旧目录升级时，先停服备份，按计划工作台的 `integration/storage-migration.example.json` 准备实际迁移清单。在计划工作台目录用 `scripts/migrate-storage.py <清单>` 预览，经核对后加 `--apply` 执行。

八类订单结果支持 SQLite 与 Excel，选源规则见 README.md。默认 Excel 输入为共享目录 `工作台数据/shared/订单汇总`。后台自动检查选中来源的变化，由独立低优先级进程复用现有业务模块，生成不可变数据批次；HTTP 请求只读取已完成数据，不解析 Excel。

## 本地使用

双击 `启动订单分析.cmd` 启动或复用后台服务，并通过浏览器打开看板。后台运行期间自动同步 Excel，无需反复运行 `main.py`。启动器检查 Excel 读取与动态服务依赖，使用共享 Python 或 `ORDER_ANALYSIS_PYTHON` 指定的解释器。

在订单分析项目根目录执行（使用项目 Python 环境）：

```powershell
..\.venv\Scripts\python.exe -m pip install -r requirements.txt
..\.venv\Scripts\python.exe server.py --open
```

以上路径从源码树的 `订单分析/` 定位共享解释器。

通过 `http://127.0.0.1:8767/` 打开页面。后台日志位于 `工作台数据/logs/orderiq/order_server.log`，自动处理日志为 `auto_sync.log` 及每批 `generate_html_*.log`。相同代码、输入/数据目录和同步间隔的运行服务会复用；升级代码后需先停止旧订单服务，再启动新版本。首次没有数据时页面自动等待，已有数据立即展示。

手动重建/检查（排错时使用）与直接运行：

```powershell
..\.venv\Scripts\python.exe main.py --check --no-open
..\.venv\Scripts\python.exe server.py --host 127.0.0.1 --port 8767
```

`--check` 遇到数据校验警告返回非零；无生成错误时仍发布完整数据。生成错误不会切换当前批次。Excel 更新后由后台自动处理；网页可见时，前台每 15 秒检查一次版本；隐藏时暂停，切回或聚焦时立即检查。发现新版本后，预加载当前看板成功后统一切换，看板、底表和导出保持同一批次。保留主体、标签、粒度、周期以及底表搜索和分页；批注编辑中延后切换，提交/取消后关闭编辑器即可同步。动态与静态看板顶部均显示“生成时间 YYYY-MM-DD HH:mm:ss”，取当前数据批次的生成时间；动态切换新批次时一并更新时间，异常时保留原时间并附简短状态。

动态看板通过服务网址访问。需要离线文件时，双击 `生成订单分析静态网页.cmd`，按菜单选择共享订单汇总、本项目 `output_file` 或自定义 Excel 目录；共享目录遵循 `SHARED_DATA_ROOT` 配置，默认选项为共享订单汇总。自定义目录可粘贴带双引号的路径，输入 `0` 可取消。通过 CMD 传入 `--input` 时跳过选择，其他生成参数继续传递。也可执行：

```powershell
..\.venv\Scripts\python.exe main.py --static
```

默认生成 `output_file/鸿蒙智行订单分析汇总_静态版.html` 并打开，可复制到其他电脑直接用浏览器查看。数据、图表、底表和原始 Excel 下载内容均嵌入一个 HTML，不需要后台服务；此入口不发布动态数据批次。输入目录与动态生成保持一致，可用 `--input` 指定，`--output` 指定 HTML 路径，`--no-open` 只生成文件。静态页的数据是生成时的快照，Excel 更新后需重新生成；批注仅保存在当前浏览器本地，不与动态服务共享。

## 只更新页面

源码服务在打开或刷新页面时更新 HTML 和资源。使用 `--web-dir` 部署时，切换到新版本的 web 目录后刷新页面。已经打开的页面可手动刷新以载入新界面。

已有动态批次或离线文件时，也可显式更新页面：

```powershell
..\.venv\Scripts\python.exe main.py --ui-only --no-open
..\.venv\Scripts\python.exe main.py --static --ui-only --no-open
```

动态命令只更新已发布批次的页面入口和资源。服务由原有启动器管理。静态命令从目标 HTML 取回原有看板和底表。可用 `--output` 指定目标。只更新页面时保留数据时间、原始工作簿和 SQLite 数据库。首次使用需先正常生成。常规手动生成也会比较完整输入和计算指纹，匹配时复用；旧静态文件可直接用 `--static --ui-only`。需要重新校验数据时运行 `--check`。

## 自动同步配置

- 空闲时每 **60 秒（1 分钟）**检查文件名、大小、修改时间等元数据；首次无已发布批次（冷启动）时立即开始处理，已有批次后指定报表的 Excel 修改时间、数据库文件版本或小订首销已发布版本变化，则等待 **60 秒（1 分钟）**复查，仍在变化则重新等待。稳定后即开始处理。
- 启动时立即检查一次；无变化不解析 Excel。构建不设 30 秒或 5 分钟的完成时限；一个任务运行期间不再启动第二个，结束后检查最新输入，连续多次改动合并。
- 输入优先级：`--input` > `ORDER_DASHBOARD_INPUT` > 显式 `SHARED_DATA_ROOT/订单汇总` > 默认的 `工作台数据/shared/订单汇总`。不再因为同级共享目录存在而静默切换。使用共享目录时仍只读。
- `ORDER_SOURCE_MODE` 默认为 `auto`，八类订单结果逐份优先只读契约 2.0，销量数据汇总优先只读 `工作台数据/database/forecast/sales-summary.sqlite3`（工作台共享目录与数据库分开部署时，按 `PLANHUB_APP_DATA_DIR` 的同级 forecast 目录定位，可用 `FORECAST_SUMMARY_DB` 覆盖）；缺库或未发布某报表时使用对应 Excel，库异常或旧库不回退。手动设置 `database`（`sqlite` 同义）仅读库（缺库不回退读 Excel），设置 `excel` 可仅读文件。默认订单库为 `工作台数据/database/order-preprocess/order-preprocess.sqlite3`，可用 `ORDER_PREPROCESS_DB` 指定其他路径。
- 只读查询 `op2_current`，按发布版本取数。生成前固定所选报表，发布前复核版本。旧单元格库和异常库均停止本轮刷新，保留已发布批次。
- 自动更新监测以下九份文件：鸿蒙智行小订退订分析.xlsx、鸿蒙智行小订选配比例分析.xlsx、鸿蒙智行首销期订单节奏.xlsx、鸿蒙智行大定选配比例分析.xlsx、鸿蒙智行锁单选配比例分析.xlsx、鸿蒙智行订单7级转化报表.xlsx、鸿蒙智行选配金统计.xlsx、鸿蒙智行SKU收敛度报告.xlsx、鸿蒙智行销量数据汇总.xlsx。前八类报表也监控同名加后缀的分表（如“鸿蒙智行大定选配比例分析_2025.xlsx”），支持省略“鸿蒙智行”前缀。新增、改存或移除分表都会触发更新；销量数据汇总只认正式文件。任一份重新保存即可触发，稳定等待期间再次修改则重新计时。
- Excel 来源只检查输入目录顶层的 `.xlsx` 工作簿，跳过 `~$` 开头的临时文件。共享输入直接从车型配置数据库读取已发布的小订与首销版本，复制为批次内的 `小订首销发布.json`。首次生成前须先在车型配置发布。自定义输入可读取该目录已有的固定 JSON 或历史整理表。只读底表 `鸿蒙智行销量数据汇总` 在 `auto`/`database` 模式下优先读取 `sales-summary.sqlite3` 并在底表中心按需导出；回退使用 Excel 时随批次复制。
- 订单服务忽略 `*.refreshing.xlsx` 和 `*.refreshing` 临时文件。它们的出现、变化或残留不会触发重建、重置稳定计时或阻止发布。销量底表只收录正式的 `鸿蒙智行销量数据汇总.xlsx`。正式文件更新仍触发同步，若生成期间正式文件发生变化，则保留上一批并在输入稳定后重试。
- 先复制独立输入快照，复制前后校验文件状态；文件损坏、被占用、读取不完整或计算失败都不切换当前批次，下个检查周期自动重试。
- `--check-seconds 60 --stable-seconds 60` 可调整间隔；`--no-sync` 只服务已有数据。后台停止或电脑关机期间不检查，重新启动后会检查当前文件。
- 每个 runtime 只允许一个自动调度器；自动处理和手动 `main.py` 共用跨进程构建锁。Windows 计算进程使用低于正常的优先级，仍需要足够内存容纳完整输入。
- 自动同步线程启动时及每次自动重建前，取得构建锁后清理遗留的 `.order-input-*` 输入快照。只处理名称和内容符合生成规则的临时目录，跳过链接、未知文件和仍被占用的快照。清理失败会记录日志，下次重试，不影响正常生成。
- 历史数据批次保留以供进行中的导出或旧页面读取；此版本不自动清理历史批次。
- 默认动态生成将工作簿的解析缓存保存在 `runtime/.cache/excel/`，每个文件名保留一份。仅当文件内容的 SHA-256、解析缓存版本和 openpyxl 版本匹配时才恢复。缓存包含业务数据，应与 runtime 一样限制访问。停服后可清除此缓存，下次生成会重新解析。
- 每次仍按当批数据计算和校验。生成器通过上一批的 `board-hashes.json` 核对计算版本、看板内容和压缩文件，匹配时复制已打包的看板，缺失或校验失败时重新打包。底表和整表下载仍使用当批输入。查看生成日志中的“Excel解析缓存命中”“动态看板复用”和“性能汇总”可对比各批次耗时。

## 数据和接口

- `../工作台数据/database/orderiq/runtime/current.json`：已完成批次指针，最后原子替换。
- `../工作台数据/database/orderiq/runtime/datasets/<dataset_id>/`：每次写入唯一目录，保存看板、底表与原始 XLSX 快照。全部文件和页面完成后原子写入 catalog.json，再切换 current.json；发布过程使用文件替换，兼容 Windows 拒绝重命名非空目录的环境。旧批次保留供已打开的网页读取。
- `../工作台数据/database/orderiq/runtime/index.html`、`assets/`：服务读取的页面入口和资源，资源文件名带内容哈希。生成器只在 runtime 中输出入口，根目录与旧入口内容完全一致的重复 HTML 会在成功发布后清理。
- `../工作台数据/database/orderiq/annotations/annotations.sqlite3`：共享批注，服务重启和生成 Excel 批次不会覆盖；可用 `--state-dir` 指向持久目录。备份应在停止服务后复制数据库。

HTTP 仅公开页面、资源和业务接口，不挂载整个数据目录。看板按主体和模块请求。底表首次访问时解压所选 Sheet，缓存命中时直接复用。普通翻页只取当前页，输入关键词后按单元格内容筛选并统计匹配行数。CSV 导出全部匹配记录，Excel 下载该批次的原始文件，保留格式、公式和全部 Sheet。

批注的集团范围作用到所有品牌和车型，品牌范围作用到自身及所属车型；车型范围仅作用到自身。数据库保存修改时间、版本和连接来源，同一条批注并发修改返回冲突，避免后保存者覆盖前一次修改。显示/隐藏偏好仍属于本地浏览器。服务不提供实名登录，来源记录不等于个人身份；部门访问控制由部署入口提供，不能直接信任浏览器自报的用户头。

接口均在应用前缀内：`api/catalog`、`api/dashboard`、`api/raw`、`api/export/csv`、`api/workbook`、`api/annotations`、`api/sync`。健康检查为 `health`，含 `application=order-dashboard` 和数据批次。允许 iframe 嵌入，页面与接口支持 HEAD。

底表查询 `api/raw` 和导出 `api/export/csv` 共用搜索条件 `q`、列筛选 `filters`、排序列 `sort` 和方向 `direction=asc|desc`。列号从 0 开始。`filters` 是 JSON 数组，例如 `[{"column":0,"values":["问界","智界"]},{"column":2,"contains":"Max"}]`。先筛选和排序，查询再分页，CSV 返回全部匹配行。

`api/raw` 加 `facet` 列号和可选的 `term` 可查该列候选值。保留其他列和全表搜索条件，返回去重后的前 200 项及匹配总数。

## 门户与正式发布

门户公共入口保持 `/orderiq/`，代理转发到独立订单服务，并剥除该前缀。页面资源、请求及下载使用相对路径，不抢占站点根 `/api/`。反代须保留公共 Host/Origin；服务使用 `--allowed-host` 显式允许门户域名。默认允许 localhost 和 127.0.0.1。HTTPS 反代同时显式设置 `--allowed-origin https://<门户域名>`，不要信任客户端传入的代理身份头。本地服务没有 Windows 身份认证。

更新代码后直接生成服务发布目录，无需先运行 `main.py` 或准备 Excel：

```powershell
..\.venv\Scripts\python.exe package_release.py --output ../releases/order-dashboard-v1
```

发布目录含服务代码、Excel 读取和计算模块、模板、配置、依赖清单及同版前端，拒绝覆盖已有目录，不包含原始业务数据、数据快照或批注数据库。可交给门户的 `New-AppRelease.ps1` 封装，类型 service、入口 server.py、dataMode external、healthPath /health。

打包器使用包内同版模板生成 `web/index.html`、内容哈希资源和 `web-build.json`，不读取开发机的 `output_file/runtime`。旧命令中的 `--runtime` 仅为兼容保留，指定后会提示忽略；模板更新后直接重新打包即可。打包成功只说明程序产物生成成功，业务数据在服务启动后按已配置的输入和持久路径生成，查询与保存仍需验收。

从发布目录启动时显式传入绝对持久路径与当前版本 web 目录：

```powershell
python server.py --input <汇总Excel目录> --data-dir <持久数据目录/runtime> --state-dir <持久批注目录> --web-dir ./web --allowed-host <门户域名> --host 127.0.0.1 --port 8767
```

服务默认路径仅方便开发，发布运行必须显式配置。持久数据目录不得放入发布版本目录或静态站点根。首次部署可直接从 Excel 自动构建，也可复制已验证的完整数据快照目录；升级复用原持久路径，不用新包覆盖批注数据。停止旧订单服务，切换同版前后端，使用相同持久路径启动并验收。门户、其他应用不需要随之停止。此仓库不自动安装 Windows 服务或修改 IIS。

验收包括主体/模块/粒度切换、来源跳转、底表搜索分页、CSV/XLSX 下载、两个浏览器间共享批注、继承范围、重启持久化及旧批次查询。业务数据、数据库、发布产物与日志不得提交 Git。


数据批次记录 Excel、已发布的小订首销版本和业务计算指纹。计算规则变化会触发重建。网页模板、CSS、前端 JS、图标，以及标题、导航顺序、模块名和粒度文案可沿用同一批次。页面继续显示该批数据的生成时间。升级时可直接复用已验证等价的上一版（61e19be）数据。其他旧批次若无法从综合指纹核实业务版本，自动同步会建立一次新基线。

## 刷新诊断

动态页点击生成时间后，独立页面在新标签打开刷新诊断，工作台内嵌页在当前看板弹窗显示只读结果。两种方式都相对当前页面请求 `api/diagnostics`，保留门户和网关的多层路径。接口在请求时读取上述自动刷新触发文件的修改时间。watched_files 的 changed 为 true 表示与已发布批次不同，null 表示基线缺失或目录不同。修改时间以纳秒整数字符串返回，避免浏览器舍入。
page_dataset 为点击时页面批次，dataset_id 为服务当前批次；page_is_current 对比两者。sync.phase 记录空闲、等待、生成或错误。input_fingerprint 可跨入口比较监听位置。commit 缺失表示运行源码版本未核实。此诊断不触发构建。
