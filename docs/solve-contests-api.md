# Solve 比赛日程订阅 API v1

Solve 原生 HTTP 客户端通过 `GET /api/v1/contests/` 读取 SolveTrail 赛事中心的公开日程。无需登录、Token 或 Cookie，无需共享 WebView 会话。请求只读取数据库快照，不刷新来源。响应为 UTF-8 JSON。

## 快速请求

本地启动后可直接运行。省略全部参数时查询全部平台和状态。

```sh
curl -i "http://127.0.0.1:8000/api/v1/contests/"
```

预计生产地址为 `https://train.xingchen7749.xyz/api/v1/contests/`。以下命令供该版本部署后使用。Windows PowerShell 中可用 `curl.exe` 调用 curl。

```sh
curl "https://train.xingchen7749.xyz/api/v1/contests/?start=2026-12-01&end=2026-12-31&platform=codeforces,atcoder"
curl "https://train.xingchen7749.xyz/api/v1/contests/?platform=leetcode-cn&status=running"
```

## 查询参数

所有参数均可省略，每项至多出现一次。使用小写平台代码和状态值。

| 参数 | 类型 | 含义和默认值 |
| --- | --- | --- |
| `start` | 日期字符串 | YYYY-MM-DD，默认上海今天 |
| `end` | 日期字符串 | YYYY-MM-DD，默认 `start` 加 30 天，合计 31 个自然日 |
| `platform` | 字符串 | 英文逗号分隔，去掉各项首尾空白并去重，默认全部。可选 `codeforces`、`atcoder`、`nowcoder`、`luogu`、`leetcode-cn`、`leetcode` |
| `category` | 字符串 | 默认全部。用英文逗号分隔多个赛事系列，去掉各项首尾空白并去重，按名称精确匹配，区分大小写 |
| `status` | 字符串 | 单选 `upcoming`、`running` 或 `finished`，默认全部 |

按 Asia/Shanghai 计算自然日，首尾均计入，最多 180 天。查询区间从起日 00:00 到结束日次日 00:00，左闭右开。比赛也按左闭右开处理。比赛开始早于查询上界且结束晚于查询下界即匹配。前一天开赛、当天仍在进行的比赛会返回，恰好在当天零点结束的比赛不会返回。返回原始完整起止时间，不裁剪跨日场次。

### 赛事系列多选

例如 `GET /api/v1/contests/?platform=codeforces,atcoder&category=Div.%202,ABC&status=upcoming` 返回即将开始的 Codeforces Div. 2 或 AtCoder ABC 比赛。分类之间取并集，再与日期、平台和状态条件取交集。合法系列与所选平台无匹配时返回空列表，`sources` 仍包含所选平台。

| 平台 | 可选系列 |
| --- | --- |
| Codeforces | Div. 1、Div. 1 + 2、Div. 2、Div. 3、Div. 4、Educational、其他 |
| AtCoder | ABC、ARC、AGC、AHC、每日训练、AWC、其他 |
| 牛客 | 周赛、小白月赛、练习赛、挑战赛、寒假营、多校、XCPC、其他 |
| 洛谷 | 公开赛 |
| 力扣中国站、LeetCode 国际站 | 周赛、双周赛、其他 |

同名系列可跨平台匹配，例如 `category=周赛,双周赛` 也会包含牛客周赛。请使用 URL 查询参数编码，尤其要将 `Div. 1 + 2` 中的加号编码为 `%2B`，例如 `category=Div.%201%20%2B%202`。

## 成功响应

HTTP 200。下例为合成数据，对应上面的双平台查询。

```json
{
  "version": 1,
  "timezone": "Asia/Shanghai",
  "generated_at": "2026-12-27T15:00:00+08:00",
  "start": "2026-12-01",
  "end": "2026-12-31",
  "count": 1,
  "sources": [
    {
      "platform": "codeforces",
      "name": "Codeforces",
      "updated_at": "2026-12-27T14:30:00+08:00",
      "state": "ok"
    },
    {
      "platform": "atcoder",
      "name": "AtCoder",
      "updated_at": "2026-12-27T14:30:00+08:00",
      "state": "ok"
    }
  ],
  "results": [
    {
      "id": "codeforces:1234",
      "platform": "codeforces",
      "platform_name": "Codeforces",
      "contest_key": "1234",
      "title": "Codeforces Round #XXX (Div. 2)",
      "category": "Div. 2",
      "start_time": "2026-12-28T22:35:00+08:00",
      "end_time": "2026-12-29T00:35:00+08:00",
      "duration_seconds": 7200,
      "status": "upcoming",
      "url": "https://codeforces.com/contest/1234"
    }
  ]
}
```

所有时间戳为 ISO 8601 字符串，含时区偏移，秒后可能有小数。日期只含年月日。

| 顶层字段 | 类型 | 含义 |
| --- | --- | --- |
| `version` | 整数 | 接口版本，固定为 1 |
| `timezone` | 字符串 | 查询时区，固定为 Asia/Shanghai |
| `generated_at` | 时间戳 | 本次请求计算状态所用的服务器时间 |
| `start`、`end` | 日期字符串 | 实际查询日期，不保证来源完整覆盖 |
| `count` | 整数 | 本次返回的比赛数量 |
| `sources` | 对象数组 | 每个查询平台一项，即使没有匹配比赛也返回 |
| `results` | 对象数组 | 一次返回快照中全部匹配比赛，按开始时间升序，同一时间按 ID 字符串升序。无匹配时为 `[]` 且数量为 0 |

### sources 来源状态

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `platform` | 字符串 | 平台代码 |
| `name` | 字符串 | 赛事中心显示的平台名称 |
| `updated_at` | 时间戳或 null | 最近成功刷新时间，从未成功时为 null |
| `state` | 字符串 | `ok` 表示最近完成的更新成功，`stale` 表示更新失败、沿用历史成功快照，`unavailable` 表示尚无成功快照 |

状态独立于匹配数量。成功快照可以为空。`ok` 不保证数据足够新，应同时检查 `updated_at`。单个平台失败不会阻止其他平台返回结果。

### results 比赛字段

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `id` | 字符串 | 稳定主键 `platform:contest_key`。同一平台编号对应的比赛改名、改期或调整时长后保持不变 |
| `platform`、`platform_name` | 字符串 | 平台代码和显示名称。力扣两站分别订阅 |
| `contest_key` | 字符串 | 平台归一化比赛编号或 slug，即使全为数字也按字符串保存 |
| `title` | 字符串 | 比赛标题 |
| `category` | 字符串 | 赛事系列，按补题 Tracker 的规则从平台、比赛编号和标题识别，例如 `Div. 2`、`ABC`、周赛、公开赛。无法识别时返回“其他”。可用同名参数筛选 |
| `start_time`、`end_time` | 时间戳 | 开始时刻（含）、结束时刻（不含） |
| `duration_seconds` | 整数 | 比赛持续秒数 |
| `status` | 字符串 | 服务器时间早于开始时为 `upcoming`，从开始到结束前为 `running`，到达或超过结束时间为 `finished` |
| `url` | 字符串 | 平台公开比赛链接 |

## 错误

```json
{
  "error": {
    "code": "invalid_date_range",
    "message": "结束日期不能早于开始日期"
  }
}
```

`error.code` 为供程序判断的字符串，`error.message` 为中文提示字符串。非 GET 返回 `Allow: GET`，HEAD 按 HTTP 约定无响应体。

| HTTP | code | 原因 |
| --- | --- | --- |
| 400 | `invalid_parameter` | 未知参数或重复参数名 |
| 400 | `invalid_date` | 格式不符、无效日期或默认结束日期溢出 |
| 400 | `invalid_date_range` | 结束日期早于开始日期 |
| 400 | `date_range_too_large` | 含首尾超过 180 天 |
| 400 | `invalid_platform` | 平台为空、含空项或未知平台 |
| 400 | `invalid_category` | 赛事系列为空、含空项或含未知系列 |
| 400 | `invalid_status` | 状态为空或不支持 |
| 405 | `method_not_allowed` | 仅允许 GET |
| 503 | `maintenance` | SolveTrail 正在升级，稍后重试 |

## 覆盖范围与安全同步

Worker 按平台替换日程快照。以该次抓取时间为基准，只保留结束时间不早于前 7 天、开始时间不晚于后 90 天的场次。该窗口会滚动，历史快照的基准可能更早。180 天是查询上限。接口不会回查历史目录，也不会补抓窗口外的比赛。

即使在窗口内也可能漏场。Codeforces 不含 Gym，AtCoder 读取比赛页和归档入口页，牛客读取 VIP 比赛页，洛谷只读列表第一页，力扣两站读取公开列表并排除私有和虚拟比赛。各站公布时间、分页和解析条件均会影响覆盖。现有适配器没有统一可靠的取消信号，v1 不提供 `cancelled`。

1. 定期按已订阅平台请求覆盖本周和提醒周期的日期范围，正常同步省略状态过滤。保留每个平台最近成功时间，避免旧响应覆盖更新的快照。
2. 按 `id` 插入或更新本地记录。开赛时间变化时撤销该 ID 的旧提醒，再根据新时间安排提醒，并重新检查课程冲突。用 `OffsetDateTime.parse` 解析时间后转为 `Instant` 比较，按展示时区拆分跨日视图，保留同一 ID。
3. 比赛可能改期到查询范围以外。即使来源为 `ok`，也不要因缺失或空数组删除日程、撤销提醒或标记取消。保留旧记录，标记待核实，可扩大查询范围或引导用户查看平台链接。
4. 对 `stale` 标明数据时间，对 `unavailable` 保留本地缓存。网络失败、维护、非预期响应或解析失败时保留原日程和提醒，稍后退避重试。400 应先修正参数。离线展示时用起止时间重新计算状态。
