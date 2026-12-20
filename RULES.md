# 识别规则说明（rules.toml）

程序把 QQ 群里的消息文本（已去掉开头的 @某人）丢给打分器，得分 ≥ `pass_score` 就当成「跑图提示词」收录；
另有几条硬性规则会直接否掉（太短、中文闲聊等）。

改动 `rules.toml` 保存后，下次点「开始运行」生效。**改坏了没关系**：程序会日志报错并回退默认规则。

## 顶层
| 键 | 默认 | 含义 |
|---|---|---|
| min_latin_letters | 20 | 英文字母（A-Za-z）少于这个数直接丢（过滤「1girl,nsfw」这种碎片） |
| min_len / max_len | 8 / 20000 | 文本长度下限/上限（上限截断） |
| pass_score | 7 | 综合得分门槛 |

## [checks] 开关
| 键 | 含义 |
|---|---|
| enable_min_latin | 是否启用字母数下限 |
| enable_zh_exempt | 中文长描述（夹很多英文 tag）豁免：关了则中文为主的一律不记 |
| enable_nlang | 自然语言英文提示词分支（长英文 + 视觉词） |

## [thresholds] 阈值
- 英文占比 = 英文字母 ÷ (英文字母 + 汉字)
- `en_high`/`en_mid`：得分档位；低于 `en_mid` 且没有强锚点、不满足豁免 → 判为中文闲聊直接拒
- `tag_pieces_ratio`/`taglist_ratio`：逗号切片里「像 tag 的片」占比阈值
- `nlang_*`：自然语言提示词的长度/英文占比/视觉词命中数下限
- `zh_exempt_*`：中文长描述豁免的长度 / 下划线 tag 数 / medium 锚点数下限

## [weights] 加分
看到键名基本就懂：`strong`(强锚点分)、`medium_*`、`weight_full/partial`(权重写法 :: {} (x:1.2))、
`uscore_*`(下划线 tag)、`pieces_*`(逗号切片数档位)、`tagpieces_bonus`、`taglist_bonus`、
`en_high_bonus/en_mid_bonus`、`nlang_bonus`、`zh_reject_penalty`。

## [anchors] 词表（**每项是正则片段**，普通词直接写，特殊字符可用正则）
- `strong`：命中就大加分，如 `1girl`、`solo`、`masterpiece`、`year 20\d\d`
- `medium`：提示词常见词，如 `best quality`、`looking at viewer`、`from side`、`artist_`
- `visual`：英文自然语言描述里的视觉词（服装、光影、镜头、构图）

> 想加词就照格式往数组里加 `'新词'`；想加一类就写正则，例如 `'artist[: ]'`。

## [regex] 正则
- `weight_syntax`：权重写法（`::`、`{{}}`、`(tag:1.2)`）
- `underscore`：下划线连词（`long_hair`）

---

## 给用户 AI 的修改模板（直接复制下面这段）

> 请阅读 `rules.toml`。它是「QQ 群聊提示词收集器」的识别规则文件（TOML 格式，带注释）。
> 帮我：<在这里写你的要求，例如「增加几个常见画师 tag：xxx、yyy」「把 pass_score 调到 6」「不要收中文为主的消息」>。
> 要求：只修改必要的键；保持合法 TOML；保留注释；输出修改后的 **完整文件内容**（用 ```toml 代码块包住），不要省略任何行。
