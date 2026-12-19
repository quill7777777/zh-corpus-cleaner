"""文本规范化、敏感词匹配、质量评价和近重复索引。"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import math
import re
import unicodedata as ud
from typing import Iterable

WIDTH = {chr(i): chr(i - 0xFEE0) for i in range(0xFF01, 0xFF5F)}
WIDTH["　"] = " "
PUNCT = str.maketrans({"。": ".", "、": ",", "「": '"', "」": '"', "『": "'", "』": "'", 
                       "“": '"', "”": '"', "‘": "'", "’": "'", "【": "[", "】": "]",
                       "〔": "[", "〕": "]"})
# 小型、可审计、非语言级转换。刻意不覆盖一对多歧义。
BASIC_T2S = dict(zip("學習實驗數據處理臺灣國語體會議測試資源圖書網絡電腦軟體開發環境標準輸出質量關係資訊應用簡報導師專業訓練與為這個對種樣貓魚鳥龍馬風雲門車間時間觀點聯繫寫讀認識產業經濟歷史區域總結變換選擇優化檢查保存記錄編碼擴展錯誤詞彙", 
                       "学习实验数据处理台湾国语体会议测试资源图书网络电脑软体开发环境标准输出质量关系资讯应用简报导师专业训练与为这个对种样猫鱼鸟龙马风云门车间时间观点联系写读认识产业经济历史区域总结变换选择优化检查保存记录编码扩展错误词汇"))
INVISIBLES = {"\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\u00ad", "\u061c", "\u200e", "\u200f", 
              *map(chr, range(0x202A, 0x202F)), *map(chr, range(0x2066, 0x206A))}
WHITESPACE = re.compile(r"\s+")
RUN = re.compile(r"(.)\1{3,}", re.DOTALL)


@dataclass(frozen=True)
class Config:
    """清洗配置；默认保留繁简，仅标记敏感词。"""
    punctuation: str = "ascii"
    script: str = "keep"
    near_threshold: float = 0.82
    near_min_chars: int = 10
    near_enabled: bool = True
    sensitive_action: str = "flag"
    min_score: float = 0.0
    jsonl_field: str = "text"
    strip_invisible: bool = True

    def __post_init__(self) -> None:
        for name, choices in (
            ("punctuation", {"ascii", "keep"}), ("script", {"keep", "t2s-basic", "custom"}),
            ("sensitive_action", {"flag", "mask", "drop"}),
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or value not in choices:
                raise ValueError(f"{name} 必须为 {', '.join(sorted(choices))}")
        for name, low, high in (("near_threshold", 0.0, 1.0), ("min_score", 0.0, 100.0)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not low <= value <= high or not math.isfinite(value):
                raise ValueError(f"{name} 应在 {low} 至 {high} 之间")
        if self.near_threshold == 0:
            raise ValueError("near_threshold 必须大于 0")
        if type(self.near_min_chars) is not int or self.near_min_chars < 2:
            raise ValueError("near_min_chars 必须是 >=2 的整数")
        if not isinstance(self.jsonl_field, str) or not self.jsonl_field.strip():
            raise ValueError("jsonl_field 必须是非空字符串")
        for name in ("near_enabled", "strip_invisible"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} 必须是布尔值")


def normalize(raw: str, cfg: Config, custom_map: dict[str, str] | None = None) -> tuple[str, dict[str, int]]:
    """仅折叠全角 ASCII 与全角空格，不进行可能改变语义的 NFKC。"""
    counts: Counter[str] = Counter()
    source = ud.normalize("NFC", raw)
    counts["nfc_changed"] = int(source != raw)
    chars = []
    for ch in source:
        if (ud.category(ch) == "Cc" and not ch.isspace()) or (cfg.strip_invisible and ch in INVISIBLES):
            counts["removed_control"] += 1
            continue
        if cfg.punctuation == "keep" and ch in WIDTH and ud.category(ch).startswith("P"):
            chars.append(ch)
        else:
            new = WIDTH.get(ch, ch)
            counts["width_changed"] += int(new != ch)
            chars.append(new)
    text = "".join(chars)
    if cfg.punctuation == "ascii":
        counts["punct_changed"] = sum(ord(c) in PUNCT for c in text)
        text = text.translate(PUNCT)
    mapping = BASIC_T2S if cfg.script == "t2s-basic" else (custom_map or {}) if cfg.script == "custom" else {}
    if mapping:
        counts["script_changed"] = sum(c in mapping and mapping[c] != c for c in text)
        text = "".join(mapping.get(c, c) for c in text)
    # 自定义映射值也会在 CLI 中验证，不允许插入换行、控制字符。
    collapsed = WHITESPACE.sub(" ", text).strip()
    counts["whitespace_changed"] = int(collapsed != text)
    return collapsed, dict(counts)


class SensitiveMatcher:
    """字典树精确匹配，支持重叠词和 ASCII 大小写不敏感；偏移为规范化文本字符索引。"""

    def __init__(self, words: Iterable[str], cfg: Config, custom_map: dict[str, str] | None = None):
        self.tree: dict = {}
        self.words: list[str] = []
        for word in words:
            clean, _ = normalize(word, cfg, custom_map)
            if not clean:
                continue
            folded = self._fold(clean)
            if folded in self.words:
                continue
            self.words.append(folded)
            node = self.tree
            for ch in folded:
                node = node.setdefault(ch, {})
            node[None] = folded

    @staticmethod
    def _fold(text: str) -> str:
        # 不采用长度可变化的 Unicode casefold，以保证偏移准确。
        return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in text)

    def find(self, text: str) -> list[dict]:
        folded = self._fold(text)
        hits = []
        for i in range(len(folded)):
            node = self.tree
            for j in range(i, len(folded)):
                node = node.get(folded[j])
                if node is None:
                    break
                if None in node:
                    hits.append({"word": node[None], "start": i, "end": j + 1})
        return hits

    @staticmethod
    def mask(text: str, hits: list[dict]) -> str:
        mask = [False] * len(text)
        for hit in hits:
            mask[hit["start"]:hit["end"]] = [True] * (hit["end"] - hit["start"])
        return "".join("*" if masked else c for c, masked in zip(text, mask))


def is_han(ch: str) -> bool:
    """覆盖常见及扩展区统一汉字、兼容汉字（Unicode 名称判定）。"""
    name = ud.name(ch, "")
    return name.startswith(("CJK UNIFIED IDEOGRAPH-", "CJK COMPATIBILITY IDEOGRAPH-"))


def quality(text: str, changes: dict[str, int], hits: list[dict]) -> tuple[float, dict]:
    """可解释的启发式 0–100 分，不是模型评审或合规认证。"""
    letters = [ch for ch in text if ch.isalnum()]
    han = sum(is_han(ch) for ch in letters)
    ratio = han / len(letters) if letters else 0.0
    repeats = sum(len(m.group()) - 3 for m in RUN.finditer(text))
    unusual = sum(ud.category(c) in {"Cc", "Cs", "Co", "Cn", "Cf"} for c in text)
    penalties = {
        "short": max(0.0, 20.0 * (1 - len(letters) / 8)),
        "low_han_ratio": 30.0 * (1 - ratio),
        "repeated_chars": min(20.0, repeats * 3.0),
        "control_chars": min(20.0, (changes.get("removed_control", 0) + unusual) * 5.0),
        "sensitive": min(30.0, len(hits) * 10.0),
        "no_alnum": 40.0 if not letters else 0.0,
    }
    score = round(max(0.0, 100.0 - sum(penalties.values())), 2) if text else 0.0
    return score, {"length": len(text), "alnum": len(letters), "han": han,
                   "han_ratio": round(ratio, 4), "repeat_excess": repeats,
                   "unusual_chars": unusual, "penalties": {k: round(v, 2) for k, v in penalties.items()}}


def shingles(text: str) -> tuple[str, frozenset[str]]:
    """忽略空白和标点后的字符二元组集合；相似度使用 Jaccard。"""
    clean = "".join(c for c in text if not c.isspace() and not ud.category(c).startswith("P"))
    clean = SensitiveMatcher._fold(clean)
    return clean, frozenset(clean[i:i+2] for i in range(len(clean) - 1))


class DedupIndex:
    """仅索引保留记录；精确匹配优先，近重复选择最高 Jaccard，平局取最早记录。"""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.exact: dict[str, int] = {}
        self.features: dict[int, frozenset[str]] = {}
        self.postings: dict[str, set[int]] = defaultdict(set)

    def check(self, text: str) -> tuple[str, int, float] | None:
        if text in self.exact:
            return "exact_duplicate", self.exact[text], 1.0
        if not self.cfg.near_enabled:
            return None
        clean, grams = shingles(text)
        if len(clean) < self.cfg.near_min_chars or not grams:
            return None
        counts: Counter[int] = Counter()
        for gram in grams:
            counts.update(self.postings.get(gram, ()))
        best: tuple[int, float] | None = None
        for record_id, common in counts.items():
            similarity = common / (len(grams) + len(self.features[record_id]) - common)
            if similarity >= self.cfg.near_threshold:
                if best is None or similarity > best[1] or (similarity == best[1] and record_id < best[0]):
                    best = record_id, similarity
        return ("near_duplicate", best[0], round(best[1], 6)) if best else None

    def add(self, text: str, record_id: int) -> None:
        self.exact[text] = record_id
        if self.cfg.near_enabled:
            clean, grams = shingles(text)
            if len(clean) >= self.cfg.near_min_chars and grams:
                self.features[record_id] = grams
                for gram in grams:
                    self.postings[gram].add(record_id)
