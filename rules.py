# -*- coding: utf-8 -*-
"""跑图提示词识别规则（可外置为 rules.toml）。

- 默认规则内置在 DEFAULT_TOML 里；首次运行会写出一份带注释的 rules.toml。
- 用户可以（让自己的 AI）直接改 rules.toml 里的词表/阈值/开关/权重；
  改坏了程序会自动回退默认规则，并在日志里报错。
- 对外接口：classify(text) -> dict(ok, score, reasons, ...)
"""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

# ============================================================
# 默认规则文件内容（会原样写到 %LOCALAPPDATA%\QQPromptCollector\rules.toml）
# ============================================================
DEFAULT_TOML = r'''# ================================================================
# QQPromptCollector 提示词识别规则（改完保存，下次运行生效）
# 每项含义见同目录 RULES.md；改坏了程序会自动回退默认规则
# ================================================================

# 英文字母（A-Za-z）数量少于这个数 -> 直接丢弃（太短的碎片不要）
min_latin_letters = 20
# 文本长度下限 / 上限（去掉 @ 后；超过上限截断）
min_len = 8
max_len = 20000
# 综合得分达到这个数 -> 判定为「跑图提示词」
pass_score = 7

[checks]
# 英文字母下限规则开关（false = 不再按字母数过滤短文本）
enable_min_latin = true
# 「中文长描述 + 英文 tag」豁免开关（false = 中文为主的一律不记）
enable_zh_exempt = true
# 自然语言长英文提示词分支开关
enable_nlang = true

[thresholds]
# 英文占比 = 英文字母 / (英文字母 + 汉字)
en_high = 0.55          # >= 这个得 +2 分
en_mid = 0.35           # >= 这个得 +1 分；低于它且无强锚点 -> 判为中文闲聊
tag_pieces_ratio = 0.7  # 「tag 片」占比达到才加 tagpieces 分（且片段数 >=6）
taglist_ratio = 0.85    # 「tag 列表」加分所需占比（且片段数 >=4、英文占比 >=0.5）
nlang_min_len = 120     # 自然语言提示词：长度下限
nlang_min_ratio = 0.6   # 自然语言提示词：英文占比下限
nlang_min_hits = 4      # 自然语言提示词：不同视觉词命中数下限
zh_exempt_min_len = 120       # 中文长描述豁免：长度下限
zh_exempt_min_uscore = 2      # 中文长描述豁免：下划线 tag 数下限
zh_exempt_min_medium = 1      # 中文长描述豁免：medium 锚点数下限

[weights]
# 强锚点（如 1girl）：基础分 + 每多一个额外 +strong_extra，最多加 strong_extra_cap 个
strong = 6
strong_extra = 1
strong_extra_cap = 3
# medium 锚点：每个 +medium_each，上限 medium_cap
medium_each = 2
medium_cap = 4
# 权重写法 :: / {{}} / (tag:1.2)
weight_full = 4     # 片段数 >=4 或有强锚点时
weight_partial = 1  # 否则
# 下划线 tag（long_hair 之类）数量
uscore_ge2 = 4
uscore_1 = 1
# 逗号/分隔符切片数量：>=4 / >=6 / >=12
pieces_4 = 1
pieces_6 = 2
pieces_12 = 4
# 片段多数像 tag、大量 tag 列表 -> 各自的加分
tagpieces_bonus = 2
taglist_bonus = 2
# 英文占比加分
en_high_bonus = 2
en_mid_bonus = 1
# 自然语言提示词分支加分
nlang_bonus = 6
# 中文硬拒时扣的分数（只用于诊断显示）
zh_reject_penalty = 10

[anchors]
# 强锚点：命中就大加分（普通词直接写；支持正则，比如 'year 20\d\d'）
strong = [
  '1girl', '1boy', '2girls', '2boys', '3girls', '3boys', '4girls', '4boys',
  'multiple girls', 'multiple boys', 'solo(?:_focus)?', 'no humans',
  'year 20\d\d', 'score_9', 'score_8_up',
]
# 中等锚点：提示词常见词（每个 +2，封顶 +4）
medium = [
  'masterpiece', 'best quality', 'amazing quality', 'high quality', 'worst quality',
  'normal quality', 'very aesthetic', 'aesthetic', 'absurdres', 'highres',
  'negative prompt', 'looking at viewer', 'looking_at_viewer',
  'official art', 'official alternate costume',
  'full body', 'upper body', 'upper_body', 'lower body', 'head only',
  'cowboy shot', 'wide shot', 'medium shot', 'close up', 'close-up',
  'from above', 'from below', 'from side', 'from behind', 'from front',
  'straight-on', 'three-quarter view', 'depth of field', 'simple background',
  'white background', 'multiple views', 'multiple_views', 'artist[: ]', 'artist_',
  'anime style', 'anime_style', 'sketch', 'illustration', 'photorealistic',
]
# 视觉词：自然语言提示词里大量出现（镜头/构图/服装/光影）
visual = [
  'composition', 'framing', 'framed', 'background', 'lighting', 'light', 'cinematic',
  'perspective', 'camera', 'shot', 'portrait', 'pose', 'posing', 'standing', 'sitting',
  'lying', 'leaning', 'wearing', 'wears', 'wear', 'worn', 'outfit', 'dress',
  'skirts?', 'shirts?', 'jackets?', 'coats?', 'gloves?', 'boots?', 'stockings?',
  'beret', 'hat', 'ribbon', 'glasses', 'necklace', 'earrings?',
  'accessor(?:y|ies)', 'hair', 'eyes', 'face', 'hands?', 'legs?', 'arms?', 'skin',
  'body', 'smile', 'blush', 'expression', 'depicts?', 'depicting', 'anime',
  'illustration', 'photograph', 'realistic', 'rendered', 'detailed', 'viewer',
  'foreground', 'silhouette', 'atmosphere', 'aesthetic', 'scene', 'style', 'poster',
  'panel', 'sketch', 'painting',
]

[regex]
# 权重写法（NovelAI/Comfy 风格）
weight_syntax = '::|\{\{|\}\}|\(\s*[^()\n]{1,80}:\s*-?\d+(?:\.\d+)?\s*\)'
# 下划线连词（booru tag 形态，例如 long_hair）
underscore = '(?i)(?<![a-z0-9_])[a-z][a-z0-9]*(?:_[a-z0-9]+){1,3}(?![a-z0-9_])'
'''

DEFAULT_CFG = tomllib.loads(DEFAULT_TOML)

# 固定（不随规则文件变化）的辅助正则
CN_CUE = re.compile(r"提示词|跑图|tag|出图|生图|关键词|咒语|负面")
URL_ONLY = re.compile(r"^\s*https?://\S+\s*$")
PURE_ZH_CHAT = re.compile(r"^[\s\u4e00-\u9fff，。！？、…~～·：；\uFF0C\u3002\uFF01\uFF1F]+$")
SENT_PUNCT = re.compile(r"[。！？!?]")
LATIN_WORD = re.compile(r"[A-Za-z]{2,}")
SEP = re.compile(r"[,，、➕＋]")


def _count_cjk(s: str) -> int:
    return sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")


def _count_latin(s: str) -> int:
    return sum(1 for ch in s if ("a" <= ch <= "z") or ("A" <= ch <= "Z"))


def strip_prefix(text: str) -> str:
    """去掉开头的 @xxx 提及。"""
    t = (text or "").strip()
    while True:
        m = re.match(r"^@[^\s@，。,:：]{1,30}\s*", t)
        if not m:
            break
        t = t[m.end():].strip()
    return t


def _is_tag_piece(p: str) -> bool:
    """像 tag 片：短、少中文、含英文词、没有句末标点、词数不多。"""
    if not p or len(p) > 80:
        return False
    if not LATIN_WORD.search(p):
        return False
    if _count_cjk(p) > max(4, len(p) * 0.35):
        return False
    if SENT_PUNCT.search(p):
        return False
    return len(p.split()) <= 7


def _merge(default: dict, override: dict) -> dict:
    out = dict(default)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _anchor_re(patterns, prefix: str, suffix: str) -> re.Pattern:
    pats = [str(p) for p in (patterns or []) if str(p).strip()]
    if not pats:
        # 永远不匹配
        return re.compile(r"(?!x)x")
    body = "|".join(f"(?:{p})" for p in pats)
    return re.compile(r"(?i)" + prefix + r"(?:" + body + r")" + suffix)


class RuleSet:
    def __init__(self, cfg: dict):
        self.cfg = _merge(DEFAULT_CFG, cfg or {})
        a = self.cfg.get("anchors", {})
        self.strong_re = _anchor_re(a.get("strong"), r"(?<![a-z0-9_])", r"(?![a-z0-9_])")
        self.medium_re = _anchor_re(a.get("medium"), r"(?<![a-z0-9_])", r"(?![a-z0-9_])")
        self.visual_re = _anchor_re(a.get("visual"), r"\b", r"\b")
        rx = self.cfg.get("regex", {})
        self.weight_re = re.compile(str(rx.get("weight_syntax") or DEFAULT_CFG["regex"]["weight_syntax"]))
        self.uscore_re = re.compile(str(rx.get("underscore") or DEFAULT_CFG["regex"]["underscore"]))


_RS: RuleSet | None = None


def configure(cfg: dict) -> None:
    """应用一份规则配置（dict）。"""
    global _RS
    _RS = RuleSet(cfg)


def get_rules() -> RuleSet:
    if _RS is None:
        configure(DEFAULT_CFG)
    return _RS


def load_file(path) -> tuple[bool, str]:
    """读 rules.toml；不存在则写出默认模板并应用默认规则。

    返回 (是否用了文件里的规则, 提示文本)。坏文件 -> 回退默认。
    """
    p = Path(path)
    if not p.exists():
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(DEFAULT_TOML, encoding="utf-8")
        except OSError:
            pass
        configure(DEFAULT_CFG)
        return True, "规则文件不存在，已生成默认 rules.toml"
    try:
        data = tomllib.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("顶层不是表")
        configure(data)
        return True, "已加载 rules.toml"
    except Exception as exc:
        configure(DEFAULT_CFG)
        return False, f"rules.toml 解析失败，已回退默认规则：{exc}"


def classify(text: str) -> dict:
    rs = get_rules()
    cfg, th, w = rs.cfg, rs.cfg["thresholds"], rs.cfg["weights"]
    checks = rs.cfg.get("checks", {})

    raw = (text or "").strip()
    t = strip_prefix(raw)
    if not t:
        return {"ok": False, "score": 0, "reasons": ["empty"]}
    if len(t) < int(cfg.get("min_len", 8)):
        return {"ok": False, "score": 0, "reasons": ["too_short"]}
    if len(t) > int(cfg.get("max_len", 20000)):
        t = t[: int(cfg.get("max_len", 20000))]

    la = _count_latin(t)
    min_latin = int(cfg.get("min_latin_letters", 20))
    if checks.get("enable_min_latin", True) and la < min_latin:
        return {"ok": False, "score": 0, "reasons": [f"latin<{min_latin}:{la}"], "len": len(t)}
    cjk = _count_cjk(t)
    en_ratio = la / max(1, la + cjk)

    pieces = [p.strip() for p in SEP.split(t) if p.strip()]
    n_pieces = len(pieces)
    tag_pieces = sum(1 for p in pieces if _is_tag_piece(p))
    tag_like_ratio = (tag_pieces / n_pieces) if n_pieces else 0

    n_strong = len(rs.strong_re.findall(t))
    n_medium = len(rs.medium_re.findall(t))
    weight_hit = bool(rs.weight_re.search(t))
    n_uscore = len({m.group(0).lower() for m in rs.uscore_re.finditer(t)})
    visual_hits = {m.group(0).lower() for m in rs.visual_re.finditer(t)}

    reasons = []
    score = 0

    if n_strong:
        score += int(w["strong"]) + min(int(w["strong_extra_cap"]),
                                        int(w["strong_extra"]) * (n_strong - 1))
        reasons.append(f"strong:{n_strong}")
    if n_medium:
        score += min(int(w["medium_cap"]), n_medium * int(w["medium_each"]))
        reasons.append(f"medium:{n_medium}")
    if weight_hit:
        if n_pieces >= 4 or n_strong:
            score += int(w["weight_full"])
            reasons.append("weight")
        else:
            score += int(w["weight_partial"])
    if n_uscore >= 2:
        score += int(w["uscore_ge2"])
        reasons.append(f"uscore:{n_uscore}")
    elif n_uscore == 1:
        score += int(w["uscore_1"])

    if n_pieces >= 12:
        score += int(w["pieces_12"])
    elif n_pieces >= 6:
        score += int(w["pieces_6"])
    elif n_pieces >= 4:
        score += int(w["pieces_4"])

    if n_pieces >= 6 and tag_like_ratio >= float(th["tag_pieces_ratio"]):
        score += int(w["tagpieces_bonus"])
        reasons.append(f"tagpieces:{tag_like_ratio:.2f}")
    if n_pieces >= 4 and tag_like_ratio >= float(th["taglist_ratio"]) and en_ratio >= 0.5:
        score += int(w["taglist_bonus"])
        reasons.append("taglist")

    if en_ratio >= float(th["en_high"]):
        score += int(w["en_high_bonus"])
    elif en_ratio >= float(th["en_mid"]):
        score += int(w["en_mid_bonus"])
    else:
        reasons.append("zh_heavy")

    if (checks.get("enable_nlang", True)
            and len(t) >= int(th["nlang_min_len"])
            and en_ratio >= float(th["nlang_min_ratio"])
            and len(visual_hits) >= int(th["nlang_min_hits"])):
        score += int(w["nlang_bonus"])
        reasons.append(f"nlang:{len(visual_hits)}")

    # ---- 硬否决 ----
    if URL_ONLY.match(t):
        return {"ok": False, "score": -10, "reasons": ["url_only"]}
    if PURE_ZH_CHAT.match(t) and not CN_CUE.search(t):
        return {"ok": False, "score": -10, "reasons": ["pure_zh"]}

    zh_exempt = bool(
        checks.get("enable_zh_exempt", True)
        and len(t) >= int(th["zh_exempt_min_len"])
        and n_uscore >= int(th["zh_exempt_min_uscore"])
        and n_medium >= int(th["zh_exempt_min_medium"])
    )
    if zh_exempt:
        reasons.append("zh_exempt")
    if en_ratio < float(th["en_mid"]) and n_strong == 0 and not zh_exempt:
        return {"ok": False, "score": score - int(w["zh_reject_penalty"]),
                "reasons": reasons + ["zh_heavy_reject"]}

    ok = score >= int(cfg.get("pass_score", 7))
    return {
        "ok": ok,
        "score": score,
        "reasons": reasons,
        "pieces": n_pieces,
        "tag_ratio": round(tag_like_ratio, 2),
        "en_ratio": round(en_ratio, 3),
        "strong": n_strong,
        "medium": n_medium,
        "uscore": n_uscore,
        "weight": weight_hit,
        "nlang": len(visual_hits),
        "len": len(t),
    }


# ============================================================
# RULES.md —— 规则说明 + 可粘给 AI 的修改模板（首次运行写到配置目录）
# ============================================================
RULES_DOC = r'''# 识别规则说明（rules.toml）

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
'''

RULES_FILE_NAME = "rules.toml"
RULES_DOC_NAME = "RULES.md"


def ensure_doc(path) -> None:
    """把 RULES.md 写到配置目录（已存在且非空就不动）。"""
    p = Path(path)
    try:
        if not p.exists() or p.stat().st_size == 0:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(RULES_DOC, encoding="utf-8")
    except OSError:
        pass
