# 本地操作手册

## 入口与环境

在 skill 所在目录解析相对路径。Windows 可用 `scripts/refs.ps1` 自动寻找带 Pillow、NumPy 的 Python 3.10+，或设 `DESIGN_REFS_PYTHON` 指向已有环境。其他系统用 `python scripts/refs.py`。联网读取使用 curl；仅显式 `--render` 需要 Python Playwright 和可启动的 Chromium 或 Edge。选择可用解释器后先执行 `--help`。上层宿主负责多模态读图和生成检索词，脚本提供可复用的站点、项目和图片操作。脚本输出 JSON，不需要单独的模型 API key。

Windows 调用示例：

```powershell
$skillBase = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $env:USERPROFILE '.codex' }
$refs = Join-Path $skillBase 'skills/find-design-refs/scripts/refs.ps1'
$project = 'D:/设计参考/海岸入口'
& $refs --project $project round --sites both --brief '研究海岸设施入口' --criteria '低机位和由近及远的通道' --image '入口构图' 'D:/参考/入口.jpg'
& $refs --project $project search artstation 'coastal bunker entrance concept paintover' --pages 2
& $refs --project $project search pinterest 'coastal industrial entrance visual framing' --topics 3
```

`--project`、可选的 `--round N`、`--verbose`、`--refresh` 放在子命令之前，其余参数放后面。每个子命令支持 `--help`。多个参考图多次传 `--image 角色 本地路径`。纯文字不传图片。自动选站由宿主根据简报决定，然后将实际站点写入 `--sites artstation|pinterest|huaban|both|all`；所有联网搜集入口以及导入/复用会校验当前轮范围。`both` 保持 A+P 的原有含义，`all` 选三站，也可 `--sites 'pinterest,huaban'` 指定组合。各站分别查询。花瓣详见 [站点与网络](sites-and-network.md)。单次调用默认使用最新轮；并行任务传明确轮号。

## 从站点拿到单图

- **A 站关键词**：`search artstation 'valorant' --start 1 --pages 3` 返回项目 ID、标题、作者 handle、页码、站点报告的总量。相关项目再 `collect https://www.artstation.com/artwork/aYYLOq --artist bdyammer`。程序先取作品详情，必要时在该作者公开作品集里匹配同一作品 ID。给作者主页，例如 `collect https://bdyammer.artstation.com/ --pages 2`，会导入指定页项目的静态图；`--start` 可接续。作品页里的 `image_url` 常为作者可展示的 large 版本。
- **A 站搜索链接**：对按 relevance 排序的关键词链接使用 `collect`。若链接还带筛选条件、相册或特定排序，按原链接范围查看页面；不以无筛选的关键词接口代替用户的指定范围。客户端渲染时可用 `search artstation QUERY --render --steps 24 --pages 2`；画集/相册用 `collect URL --render --steps 24` 收集列表中的作品链接，再逐件展开。显式打开某作品时可用 `collect URL --render` 补读网页大图。个人站点自定义域名先找作者已公开的 ArtStation 链接。
- **P 站关键词**：`search pinterest QUERY --topics 4` 从公开搜索索引发现带数字 ID 的 Ideas 页，解析这些主题中的静态图。该索引不可用、结果过少或关键词过于宽泛时，用宿主的网页搜索找 `site:pinterest.com/ideas/` 或 `/pin/` 的具体页面，再 `collect URL`。限定 P 站时，搜索引擎仅用于定位 P 站链接。
- **P 站公开链接**：`collect https://www.pinterest.com/ideas/orange-sunset-clouds-painting/948627382191/`。兼容旧 Redux 数据与新版单 Pin Relay 的 `images_orig`；备用路径只选实际出现在页面、与 OG 主图散列相同的 originals 地址。尊重核实后的 canonical 单图链接，不把推荐图当主图、不猜直链。新格式兼容目前限定单 Pin；Ideas/画板仍遵守原有成员范围。用数字或不透明字符串记录站内标识；同一图片后来核实单图来源时更新出处，保留编号。画板必要时加 `--render` 读取成员链接。related_ideas 是补查线索，由任务范围决定是否跟进。
- **备用导入**：网页结构变化时可用宿主浏览器正常查看公开网页，确认每张图确实属于指定项目/画板后，将真实页面记录写为 UTF-8 JSON 数组，执行 `import 文件.json`。每项必填 `site,remote_id,url,source`，可选 `thumb,artist,title,caption,width,height`。site 使用 artstation、pinterest 或 huaban；remote_id 是字符串；source 填作品/主题/画板页，url 和 thumb 填实际页面提供的本站图片 CDN 地址。未知作者留空，转存账号与创作者分开辨认。
- `status --list projects` 重看未展开的作品。发现、扩展、失败信息会写入项目。分页或滚动预算是每次操作的大小；深挖可接续到末页、公开上限或真实错误。遇到服务器限流时尊重等待时间并缩减并发。遇到需要登录或人机验证的页面，优先核对公开作者作品集或同站可读的来源，不能核实的部分写进覆盖说明。

## 候选板、目检和下载

```powershell
& $refs --project $project board --match layout ref:1 --aspect landscape --mode grid --limit 24
& $refs --project $project status --list items --offset 0 --limit 50
```

`board` 无匹配参数时也能输出编号候选板。颜色任务用 `--match color ref:1 --mode palette`，光影用 `--match light ref:1 --mode gray`。多个 `--match` 可组合，例 `--match color ref:1 --match layout ref:2`。可用上一轮的 `id:23` 代替本地参考。每项输出稳定编号；`check_similar` 是基于差异哈希、画幅与均色的疑似重复编号对，目检后决定。返回的 `boards` 是本次生成的板文件；按返回列表打开查看。先按 `--ids 2,5,8-23` 分批可避免在不相关图上花时间。显式要求横图/竖图时，请在最终原图再次确认。

读图后把决定存为 UTF-8 JSON，例如：

```json
[
  {"id": 23, "decision": "keep", "category": "入口动线", "reason": "左下栏杆延伸至右上亮门，入口是明确终点。", "order": 1},
  {"id": 27, "decision": "reject", "reason": "入口被前景货箱完全遮挡。"}
]
```

编号替换为真实的本轮编号。可先用 `shortlist` 保存复选，只有 `keep` 会导出；未作决定的默认为 candidate。执行 `review 决策.json`，再 `export`。可通过再次 review 修改决定。原始文件存入 `原图/[分类]/`，全项目索引在 `交付/图片来源.csv`，本轮对照板在 `交付/第NNN轮/`。来源页、远端标识、直链、尺寸、实际文件散列、轮次和理由均可回溯。相同字节复用同一文件，CSV 可有多条引用。遇到部分失败会保留成功项并给出具体 ID；修复后重跑同一轮 export，已验证原图可复用。中断的传输在 CDN 提供有效 ETag / Last-Modified 且支持区间读取时续传，否则重新获取缺失文件。

**构图标注**：目检后给实际图片写一个标注数组，例如 `[{"points":[[0.11,0.84],[0.48,0.61],[0.75,0.42]],"label":"护栏指向入口"}]`。各点采用图像左上角为原点的 0–1 比例。执行 `annotate 23 标注.json`，优先在已下载原图的展示副本上画箭头。不要把预设示例坐标套用到别的图。

## 续找和恢复

```powershell
& $refs --project $project status --list rounds
& $refs --project $project --round 1 status --list items
& $refs --project $project round --inherit 1 --parents 23 --brief '沿23的引导，换成横向工业场景' --criteria '栏杆或管线收束至远处入口'
& $refs --project $project search artstation 'industrial entrance foreground converging pipes environment concept'
```

新轮可明确更换 `--sites`。沿父图读图后生成新关键词；父编号本身无需重复下载。刚搜到的新候选用 `board --match layout id:23 --fresh --aspect landscape`；`--fresh` 排除以前轮次已收集过的编号和已有原图。要主动重用已有可见候选，执行 `reuse 23,31`，再在普通候选板里比较。只想回看、修改或重导上一轮时直接指定 `--round`。项目里的 `.design-refs/catalog.sqlite3` 保存轮次、参考图职责、候选、项目链接、反馈、得分和事件；用 `status --list history` 可检查搜索记录。将整个项目目录搬走可以保留内部引用；原图交付单独使用时可只分发原图和交付目录。


## 分层预览与紧凑输出

`board` 默认 limit=24：无 match 时在下载之前截取本批；有 match 时先扫描至多 96 张缩略图，再展示前 24。可用 `--scan-limit N` 调节扫描量。`--offset N` 跳过候选，`--unseen` 排除本轮已生成板的编号（先确认旧板确实已看）；`--ids` 指定的编号不受 unseen 排除。不同批次板使用内容签名，不互相覆盖。失败缩略图不再自动回退下载原图。

```powershell
& $refs --project $project board --limit 24
& $refs --project $project review '.design-refs/初筛.json'
& $refs --project $project board --unseen --limit 24
& $refs --project $project inspect --ids 3,7,12 --frames 4
```

inspect 一次最多 12 个明确编号，获取精选图到可复用原图缓存，输出最长边 1280 的静态预览；GIF 抽样 4 帧（可设 2–8），记录真实帧号和时间。它不自动入选或导出。后续原图 export 复用同份传输缓存。视频封面不等于视频关键帧，必要时用正常网页观看少量入围视频。

GIF 全部帧的时长有效时按时间抽样；缺失/零时长改按帧号抽样，输出 timing_known=false，不编造秒数。选好关键帧后在 review 记录 `"frame": 25`（从 0 计数）；`"order": 1` 指展示顺序。未提供这两个字段会保留原值，显式 null 清除。export 校验帧号是否越界。

status 列表默认最多 24 条；items 默认省略冗长 CDN 地址，用 `--verbose` 查看完整记录。过长结果数组只打印前 24 项；related 线索最多 8 项、错误最多 3 项，同时保留总量和 full_result 路径。每次成功调用完整输出存到 `.design-refs/last-result.json`（下次调用覆盖）；永久来源和过程仍在数据库 events/items。仅需要某条详情时不要打印整份历史。

## 一次生成交付

```powershell
& $refs --project $project export --review '.design-refs/最终选择.json' --title '人物冲击特效参考'
```

`--review` 可选：先提交已目检的决定，再按 keep 生成原图、编号板、离线图集、说明、来源 CSV、交付清单、ZIP。展示顺序由 review.order 决定，未指定的按编号排在后面。动态图用指定 frame 生成完整尺寸 PNG，原动画另存并可从图集打开；静态预览最长边 1280。未指定帧的动画在图集中播放原文件，同时给出警告，不用第一帧填对照板。生成器不会替宿主选择图片或帧。

本轮图集与说明位于 `交付/第NNN轮/`；ZIP 为 `交付/第NNN轮_参考图集.zip`，只包含本轮交付及引用的原图，解压后按原目录结构打开图集。全项目 `交付/图片来源.csv` 保持原格式。本轮另有 `本轮来源.csv` 和 `交付清单.json`，记录帧号、有效时间、理由及文件散列。部分失败会列出具体编号，检查后再交付；重跑复用已验证文件。不要再临时编写同类 HTML、说明或 ZIP 代码。

## 合并已确定的步骤

将参数数组写入 JSON；无需 shell 命令或转义整段代码。例如已核实两个入口，收集后等待看板：

```json
[
  ["collect", "https://www.pinterest.com/pin/已核实编号/"],
  ["collect", "https://www.pinterest.com/ideas/已核实主题/完整编号/"],
  ["board", "--unseen", "--limit", "24"]
]
```

替换为实际链接后执行 `batch '.design-refs/步骤.json'`。也可用 `[["review",".design-refs/初筛.json"],["inspect","--ids","3,7","--frames","4"]]` 保存已完成的初筛再大图复核。文件参数的相对路径均相对项目目录；全局参数放 batch 之前。批次固定当前项目和轮次，串行执行，保留站点节流；任一步错误就停止并报告 skipped。完整单步结果保存在 `.design-refs/batches/`，控制台仅显示摘要。

board/inspect 必须是最后一步，让宿主实际查看后再决定；不允许嵌套 batch、换项目/轮次或把未完成的视觉判断提前写成决定。合并操作只减少往返，不改变检索范围、候选数量、大图复核或用户的质量标准。
