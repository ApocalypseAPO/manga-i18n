# Manga I18n 本机 API

所有路由相对于 `http://127.0.0.1:18181/v1`，例如 `GET /options` 的实际地址是 `http://127.0.0.1:18181/v1/options`。会话号、业务授权与批次使用规则见上级 [SKILL.md](../SKILL.md)；本文件说明调用方式与接口本身。

## 公共约定

| 项目 | 约定 |
| --- | --- |
| 传输 | 仅本机。Host 为 `127.0.0.1:18181` 或 `localhost:18181`，不发送 `Origin` 或 `Sec-Fetch-Site`。POST 发 UTF-8 JSON 对象，空对象为 `{}`。GET 使用 URL 编码的查询参数。默认返回 JSON，预览为 JPEG |
| 会话头 | 所有请求都带 `X-Conversation-Id`，值为本对话窗口固定的 32 位小写 UUIDv4。生成、跨进程复用和保管规则见 SKILL.md。严格匹配 `^[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}$`。会话号用于本机记账，无账号登录或真实身份校验 |
| 批次头 | 在批次内增加 `X-Batch-Id`，取自 `begin` 的 `batch_id`；`import`、`begin` 和 `undo` 必须省略此头。批次结束后查询落盘结果也省略此头。审计查询可单独传 `batch_id` 参数 |
| 其他 ID | 响应头 `X-Operation-Id` 标识一次调用；创建和撤回不产生审计号。块 ID 来自 `pages`、`manuscript` 或 `blocks` 的响应。所有 ID 遵循会话号相同的 32 位格式；页码和计数不是 ID |
| 路径 | 使用本机绝对路径。Windows JSON 可用正斜线。先建好父目录。禁止网络路径、符号链接和服务私有目录。工程路径固定 `.mi18n`，同名创建与导出会被拒绝 |
| 页码 | 从 1 开始，按工程内页面顺序计数。单页用 `page`。POST 多页用 `"pages":[2,5]`，GET 用 `?pages=2&pages=5`。不可重复或传空列表。支持多页的接口未传时默认全部，`select` 只选一页，`preprocess` 不接受页码 |
| 语言 | `source`、`target` 使用 `options` 返回的英文名称，如 `Japanese`、`English`、`Simplified Chinese`。仅源语言支持 `Auto`。未知字段会报 422 |

## 客户端示例

Python 标准库示例。只在新对话第一次调用时创建会话号；若每个命令都是新进程，显式传入已保存的同一会话号。使用实际返回的批次号和块 ID 替换示例值。

```python
import json, uuid
from urllib.parse import urlencode
from urllib.request import Request, ProxyHandler, build_opener
from urllib.error import HTTPError

base = "http://127.0.0.1:18181/v1"
client = build_opener(ProxyHandler({}))
# conversation_id = uuid.uuid4().hex  # 仅本窗口首次创建时运行，并在对话内保留

def call(route, conversation_id, *, batch_id=None, query=None, body=None):
    url = base + "/" + route
    if query:
        url += "?" + urlencode(query, doseq=True)
    headers = {"X-Conversation-Id": conversation_id}
    if batch_id is not None:
        headers["X-Batch-Id"] = batch_id
    payload = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    try:
        with client.open(Request(url, payload, headers), timeout=1800) as r:
            return r.read() if r.headers.get_content_type() == "image/jpeg" else json.load(r)
    except HTTPError as err:
        raise RuntimeError(err.code, err.headers.get("X-Operation-Id"),
                           err.read().decode("utf-8", "replace")) from err

# 独立示例，按意图选用
# call("status", conversation_id, query={"path": project})
# call("pages", conversation_id, batch_id=batch, query={"pages": [3, 5]})
# call("end", conversation_id, batch_id=batch, body={"summary":"复核第 3、5 页文字，未改动内容。"})
```

PowerShell 7（`pwsh`）示例，与上面的 Python 示例二选一。`-NoProxy` 与 `-SkipHttpErrorCheck` 需要 PowerShell 7；不要改用旧版 `curl` 别名。

```powershell
$base = "http://127.0.0.1:18181/v1"

function Invoke-Mi18n {
    param(
        [Parameter(Mandatory)][string]$Route,
        [Parameter(Mandatory)][string]$ConversationId,
        [string]$BatchId,
        [hashtable]$Query,
        [object]$Body,
        [switch]$Binary
    )

    $url = "$base/$Route"
    if ($Query) {
        $pairs = foreach ($key in $Query.Keys) {
            foreach ($value in @($Query[$key])) {
                [Uri]::EscapeDataString([string]$key) + "=" + [Uri]::EscapeDataString([string]$value)
            }
        }
        $url += "?" + ($pairs -join "&")
    }

    $headers = @{ "X-Conversation-Id" = $ConversationId }
    if ($BatchId) { $headers["X-Batch-Id"] = $BatchId }

    $method = if ($null -ne $Body) { "POST" } else { "GET" }
    $request = @{
        Uri = $url
        Method = $method
        Headers = $headers
        TimeoutSec = 1800
        NoProxy = $true
        SkipHttpErrorCheck = $true
    }
    if ($null -ne $Body) {
        $request.ContentType = "application/json; charset=utf-8"
        $request.Body = [Text.Encoding]::UTF8.GetBytes(($Body | ConvertTo-Json -Depth 20 -Compress))
    }

    $response = Invoke-WebRequest @request
    if ($response.StatusCode -ge 400) {
        $operation = $response.Headers["X-Operation-Id"]
        throw "HTTP $($response.StatusCode) $operation $($response.Content)"
    }
    if ($Binary -or $response.Headers["Content-Type"] -like "image/*") {
        return ,$response.Content
    }
    return ($response.Content | ConvertFrom-Json)
}

# 独立示例，按意图选用
# $conversationId = [guid]::NewGuid().ToString("N")  # 仅本窗口首次创建时运行，并在对话内保留
# Invoke-Mi18n -Route status -ConversationId $conversationId -Query @{ path = $project }
# Invoke-Mi18n -Route pages -ConversationId $conversationId -BatchId $batch -Query @{ pages = @(3, 5) }
# Invoke-Mi18n -Route end -ConversationId $conversationId -BatchId $batch -Body @{summary="复核第 3、5 页文字，未改动内容。"}
```

## 工程、批次与审核

| 路由 | 输入 | 行为与返回 |
| --- | --- | --- |
| `GET /options` | 无 | 返回支持的语言、输入输出后缀、样式默认值、工具与 POST 路由名 |
| `POST /import` | 必填 `path` 和非空 `inputs`，可选 `source`、`target` | 单独创建，不带批次头。只允许新路径。成功返回 `created=true`、绝对路径和页数等统计，已落盘。不进入应用审核、审计和批次撤回 |
| `GET /status` | 可选 `path` | 无批次头查已保存工程，不传路径查主窗口当前工程。带批次头查本批草稿，若传路径须与批次一致。未创建返回 `exists=false`。已有工程返回下方处理统计；磁盘查询还提供 `latest_batch`、`latest_state`、`locked` |
| `POST /begin` | `path` 和 `page_ids`，非空、不重复的页面 UUID 数组 | 仅锁定申请的页。返回 `batch_id`、`actor`、`path`、`state=active`、`locked_page_ids`、工程全序及处理统计。须先保存桌面修改并等待已有任务结束 |
| `GET /progress` | 建议带批次头 | 返回 idle、active 或 review。所属会话可查询 `batch_id`、`path`、`locked_page_ids` 和 `progress.step/index/total`。可在计算期间另开连接轮询 |
| `POST /cancel` | `{}`，需批次头 | 请求停止当前计算，在页面或步骤边界生效。返回 `cancelling=true`，确认停止后核查草稿。不会结束批次或丢弃之前成功的请求 |
| `POST /end` | 需批次头，`{"summary":"第 3 页修正对白并排版，右上角招牌留待核对。"}` | summary 必填，去除两端空白后 1 至 2000 字。仅导出返回 exported 并解锁。含编辑时进入 review，返回说明和锁定页。清除客户端批次头，停止读写草稿 |
| `GET /audit` | 可选 `path`、`batch_id`、非负 `offset` | 返回 `total`、`counts`、`operations`、`batches`、`reviews`。操作从新到旧，每次最多 100 条。`batches[].summary` 是送审说明，`pages` 按页面 UUID 列出已审完的操作和 accept / reject。混合结果也可能是 approved，须逐页核实。导出不生成审核项 |
| `POST /undo` | `path`、`page_id`、`batch_id` | 不带批次头。仅原会话能请求目标页最近一次已接受修改的回退，两个 ID 从磁盘状态的 `undo_by_page` 取得。用户在桌面弹窗确认后返回 `state=undone` 并消耗该页回退点。取消返回 409，保留回退点。不生成审批项或审计记录，无须 end。不改已交付文件 |

**从页面身份定位。** 磁盘 `GET /status?path=…` 返回等长的 `page_ids` 与 `page_names`，索引 0 对应第 1 页。每页持有唯一的 32 位小写 UUIDv4，重名、相同像素也各自独立。`locked_page_ids` 是占用中的页面，`undo_by_page` 是可回退的页面 ID 到批次号的映射，可包含刚被移除的页。`locked=true` 仅表示有页面正在处理或待审。不同会话可对同一工程不重叠的页分别开批，计算请求串行执行。重叠或超出申请范围返回 409。批次带头查询时 `page_ids` 为草稿完整顺序，`locked_page_ids` 为此批占用的页。

```python
status = call("status", conversation_id, query={"path": project})
selected = [status["page_ids"][i-1] for i in (3, 5)]
opened = call("begin", conversation_id, body={"path": project, "page_ids": selected})
batch = opened["batch_id"]
numbers = [opened["page_ids"].index(pid)+1 for pid in selected]
pages = call("pages", conversation_id, batch_id=batch, query={"pages": numbers})
```

只在当前批次中使用上述页码。省略 pages 表示整篇，未申请全部页面时要显式限定每次查询、修改和导出的范围。HTTP 不提供审批接口。只读批次也须提交说明。每个成功的页面修改请求在涉及页上各生成一个操作块。已拒绝的前置步骤不会随之后的接受复活，无法独立执行的后续操作会标明原因并拒绝。

创建请求示例创建请求示例：

```json
{"path":"D:/Manga/星港/第001话.mi18n","inputs":["D:/Manga/星港/素材/第001话.cbz"],"source":"Japanese","target":"Simplified Chinese"}
```

素材按 `inputs` 的顺序装入，单层图片目录按文件名自然排序。支持 PNG、JPG/JPEG、BMP、TIF/TIFF、WebP、AVIF、CBZ/ZIP、CBR/RAR、CB7/7Z、CBT/TAR、PDF、EPUB，实际解码取决于本机组件。普通导入默认为 `Auto` 到 `Simplified Chinese`。单独传入 Comic Translate v2 的 `.ctpr` 时保留其已有内容和语言，不与其他输入混用，不靠改后缀转换。

处理统计包括 `page_count`、`current_page`、`processed`、`processed_pages`、`requires_approval`、`detected`、`recognized`、`translated`、`masks`、`patches`、`rendered`。处理痕迹包括检测或修复记录、已有块、框、掩膜、补丁、渲染层、样式、跳过标记、图像修改历史和工程上下文等。即使检测结果为空也可能标为已处理。`requires_approval` 是给 DSH 的对话授权提示，**服务端不会代为征求许可**。

## 整篇重置与页面查询

以下接口均需批次头，查询也限定在选定的批次草稿内。

| 路由 | 输入 | 行为与返回 |
| --- | --- | --- |
| `POST /preprocess` | `{}` 或指定 `source`、`target`、`ocr`、`inpainter` | 每次都从全部原漫画页重新生成检测块、OCR 和修复结果。清空旧译稿、框、掩膜、修复、版式、跳过标记、图像编辑历史和旧处理报告。保留原页、顺序、分组、语言选择及审计与撤回记录。拒绝 pages、skip 和授权布尔值。返回处理统计。初译须由 DSH 另行回填 |
| `GET /pages` | 可选 `pages` | 返回 `pages[]`，含 page、page_id、name、width、height、source、target、skip、processed、各项统计、style 和 blocks。每块含 id、box、angle、source_text、translation、style |
| `GET /manuscript` | 可选 `pages`、`missing=true`、`find=关键词` | 精简非跳过页原稿。返回 `pages[].page/page_id/source/target/blocks`，块内有 id、source_text、translation。missing 只返回没有译文的块，find 在原文和译文中作字面搜索 |
| `GET /preview` | 必填 `page`，可选 `size`、`guides`、`original` | JPEG 预览，最长边 128–2048，默认 960。默认看成图。`guides=true` 叠加可见框与掩膜，当前无笔迹时显示上次清除的掩膜，便于定位残字。`original=true` 取未清除的原图，不叠加标注。定位时将缩略图坐标按比例换回原图尺寸 |
| `POST /select` | `{"pages":[3]}` | 将选中页设为工程当前页并刷新审核预览 |

## 细化第一项 · 原漫画编排

每轮先问用户是否调整过页序，再重新获取顺序。只有用户在对话中明确同意具体清单后，才可发送带批次头的 `POST /arrange`。`confirmed` 必须为 JSON 布尔值 true，它记录本轮授权声明。原素材和工程文件均不会被删除。每批只做一次编排，不与内容修改或导出混用。以下各行独立使用，所有页面 ID 取实际返回值。

| action | 其他正文参数 | 锁定范围和效果 |
| --- | --- | --- |
| move | `page_id`、可选 `before`、`confirmed:true` | 申请被移动页，以 UUID 定位到 before 指向页的前面。省略 before 移到末尾，不可指向自身 |
| insert | 非空 `inputs`、可选 `before`、`confirmed:true` | 开批时选择插入点对应的页，追加时选末页。按 inputs 顺序在 before 前插入，省略则追加。素材规则同创建，不接受工程文件。应用给每个新页分配 ID 并独立送审 |
| remove | `page_id`、`confirmed:true` | 申请待移除的页。草稿保留该页供审核，`proposed_order` 为拟删除后的顺序。不能移除唯一一页 |

```python
# 已征得用户同意，将刚核对过的第 8 页移到第 5 页前
ids = status["page_ids"]
batch = call("begin", conversation_id, body={"path": project, "page_ids": [ids[7]]})["batch_id"]
call("arrange", conversation_id, batch_id=batch,
     body={"action":"move", "page_id":ids[7], "before":ids[4], "confirmed":True})
call("end", conversation_id, batch_id=batch, body={"summary":"将原第 8 页移至原第 5 页前，保留译文和修图。"})
```

编排响应包含草稿的 page_ids、page_names 和页数。送审后等待桌面决定，再用不带批次头的 status 重读真实顺序。多次移动按用户确认的清单分批提交，前一项被拒绝或顺序超出预期时暂停复核。

## 精修与译稿

以下操作需要活动批次。`settings`、`detect`、`ocr`、`segment`、`clean`、`reset_clean`、`clear_boxes` 可用 `pages` 限定页面，未指定时影响全篇。可设置 `source`、`target`、`skip`。OCR 可选 `Default`、`Manga OCR`、`Pororo`。修复器可选 `AOT`、`LaMa`、`MI-GAN`。默认工具为 `Default` 和 `AOT`，工具只对当次请求生效。

| 路由 | 示例请求体或参数 | 修改范围 |
| --- | --- | --- |
| `POST /settings` | `{"pages":[1,2],"source":"Japanese","target":"Simplified Chinese","skip":false}` | 指定页的语言与跳过状态 |
| `POST /detect` | `{"pages":[1]}` | 替换选定页全部文字块和旧 ID，清除其原文、译稿、掩膜与渲染文字。重新取块 |
| `POST /ocr` | `{"pages":[1],"ocr":"Default"}` | 识别已有框，覆盖所选页原文；先确认存在文本框 |
| `POST /segment` | `{"pages":[1]}` | 按已有块生成去字掩膜，替换该页旧笔迹 |
| `POST /patch` | `{"page":1,"mode":"paint","points":[[80,91],[85,102]],"width":5,"sample":[74,90]}` | 修复补丁层直接覆色，与掩膜独立。原图像素坐标，1–30000 个点。paint 为点或折线，rect 需两个对角点（含端点），erase 只擦手绘覆色。笔宽 width 为整数 1–1024，默认 12。覆色可指定 color（`#RRGGBB`）或 sample（从底图及补丁取色，忽略译文），二选一，默认白色。擦除不传颜色。返回 color 和 patch_count，按页送审 |
| `POST /brush` | `{"page":1,"mode":"paint","points":[[80,91],[85,102]],"width":12}` | 原图像素点或折线。paint 添加，erase 擦除，clear 清空掩膜。宽度 1–1024，默认 25，最多 30000 个点。clear 可省略 points |
| `POST /clean` | `{"pages":[1],"inpainter":"AOT"}` | 按现有掩膜生成修复补丁，随后清空掩膜 |
| `POST /reset_clean` | `{"pages":[1]}` | 移除所选页全部修复补丁 |
| `POST /clear_boxes` | `{"pages":[1]}` | 清空该页所有文本块、框与渲染文字，保留修复补丁 |
| `POST /blocks` | 必填非空 `items`，可选 `render` | 创建、更新或移除块。默认不重排。返回与输入顺序一致的 `ids` 和工程统计 |
| `POST /translations` | 必填非空 `items`，可选 `render` | 只回填列出的块，默认重新排版涉及页。返回 ids 和工程统计 |
| `POST /replace` | `{"pages":[1,2],"field":"translation","find":"旧名","replacement":"新名"}` | 全部字面命中，返回 `matches`。默认字段 translation，另可选 source_text。改译文时会重排选定页。find 不可为空 |
| `POST /render` | `{"pages":[1],"style":{"font":"Microsoft YaHei","size":28,"align":"center"}}` | 重建选定页可编辑文字层。指定样式字段更新页面设置 |

**块编辑**　`POST /blocks` 的每项必须有 page。新建不传 id，必须有 box。修改已有块传 id 和需要修改的字段。删除只传 page、id 和 `remove:true`。box 为原图像素 `[左,上,右,下]`，原点在左上角，右大于左、下大于上，不能越界。angle 为 −360 至 360 度。原文、译文每项最多 12000 个字符。以下同一请求示例是新增一块并修改另一块，实际操作只传用户授权的项目。

```json
{"items":[{"page":1,"box":[100,120,340,280],"source_text":"こんにちは","translation":"你好！","style":{"bold":true}},{"page":2,"id":"实际块ID","angle":-8.5,"style":{"outline":null,"vertical":true}}],"render":true}
```

**回填译稿**　`POST /translations` 每项必填 page、id、translation，建议把刚读取的原文逐字传入 expected_source，避免错位。空字符串表示清空译文。以下 ID 须替换成实际返回值。

```json
{"items":[{"page":1,"id":"实际块ID","expected_source":"ありがとう","translation":"谢谢。"}],"render":true}
```

同一次块编辑或回填不能重复同一 ID。页号、块 ID 或预期原文校验失败时本请求整组不写入。两类修改都会清除受影响页旧文字层；`render=false` 暂不重建，后续要显式渲染。单块改译也应核对整页。修改框后如需去字，应另行生成或调整掩膜并修复。

**样式**　块级覆盖优先于页面和默认值。blocks.style 替换该块局部覆盖，传 `{}` 清除。字号上限 size 为 4–512，下限 minimum 为 1–512，两者相同可固定字号；spacing 为 0.2–6；align 为 left、center 或 right；颜色用 `#RRGGBB`；outline 为颜色或 null，width 是 0–30 的描边宽度；vertical 为 null 时自动判断。字体应已安装。

```json
{"font":"Microsoft YaHei","size":36,"minimum":6,"spacing":1,"color":"#000000","align":"center","bold":false,"italic":false,"underline":false,"outline":"#ffffff","width":1,"vertical":null,"rtl":false}
```

## 导出和故障处理

`POST /export` 需要活动批次。path 指向不存在的 .cbz、.zip 或 .pdf 文件。默认全卷，可用 pages 指定页及顺序。使用 PNG 页面。默认 `rerender=true`，可传临时 style；`rerender=false` 使用已有文字层，适合保留手工版面。默认 `allow_missing=false`，有非空原文缺译时拒绝，跳过页保留现有画面。仅在用户同意后允许缺译。示例：

```json
{"path":"D:/Manga/星港/成品/第001话-zh-CN.cbz","rerender":false,"allow_missing":false}
```

成功返回 `path`、`page_count`、`exported=true`，文件已写入目标，无须审批。此后仅可查询、继续导出到其他新路径或调用 `POST /end`。同批编辑被拒绝或撤回不影响成品，导出当前草稿时须注意其中可能含待审修改。

批次中每次调用计一次，包括查询、失败、取消和轮询，整篇预处理算一次。审计、审核决定、撤回快照随 `.mi18n` 保存。纯创建不审计，工程外的查询不写入工程。断线后可通过进度与审计核实；用户也可在桌面停止请求，再中断会话并送审。应用重启会恢复未完成的工作副本。多个成品逐个发布，若文件被占用，关闭占用程序后由用户重试。

| 现象 | 处理 |
| --- | --- |
| 401 / 403 | 核实 32 位会话号、当前窗口批次号、Host 和请求来源。不得使用其他窗口的身份 |
| 404 | 核对目标绝对路径、是否已创建、路由名及应用版本 |
| 409 | 检查是否繁忙、未保存、目标已存在、块已变化、缺译或已进入审核。先核实进度与草稿，再决定下一步 |
| 422 | 检查 UUID 格式、是否误带批次头、正文、路径、语言、页号、坐标和参数范围。整篇预处理不接受局部参数 |
| 500 / 超时 / 断线 | 记录可用的操作号，查询状态、进度和审计。创建请求核对目标文件与页数，撤回请求核对 `undo_by_page`。不要重复提交结果未知的创建、覆盖、追加或打包请求 |
