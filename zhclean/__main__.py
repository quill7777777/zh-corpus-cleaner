"""命令行入口：python -m zhclean。"""
from __future__ import annotations

import argparse
from dataclasses import fields
import json
from pathlib import Path
import sys
import unicodedata

from . import __version__
from .core import Config
from .pipeline import run


def load_object(path: Path) -> dict:
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(obj, dict):
        raise ValueError(f"{path.name} 必须是 JSON 对象")
    return obj


def load_map(path: Path) -> dict[str, str]:
    obj = load_object(path)
    for k, v in obj.items():
        if (len(k) != 1 or not isinstance(v, str) or len(v) != 1 or
                any(ch.isspace() or unicodedata.category(ch).startswith("C") for ch in (k, v))):
            raise ValueError("繁简自定义映射仅接受单个非空白、非控制字符到单个字符的 JSON 对象")
    return obj


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m zhclean", description="离线中文语料清洗与质量报告")
    p.add_argument("input", type=Path, help="UTF-8 TXT/JSONL 文件或目录")
    p.add_argument("-o", "--output", type=Path, default=Path("output"), help="输出目录（默认 output）")
    p.add_argument("--config", type=Path, help="JSON 配置对象")
    p.add_argument("--sensitive-words", type=Path, help="UTF-8 词典，一行一词，# 开头为注释")
    p.add_argument("--script-map", type=Path, help="custom 繁简模式的单字 JSON 映射")
    p.add_argument("--punctuation", choices=["ascii", "keep"], help="标点规范化模式")
    p.add_argument("--script", choices=["keep", "t2s-basic", "custom"], help="繁简模式")
    p.add_argument("--sensitive-action", choices=["flag", "mask", "drop"], help="敏感词处理")
    p.add_argument("--near-threshold", type=float, help="近重复阈值")
    p.add_argument("--near-min-chars", type=int, help="近重复最短字符数（去空白及标点后）")
    p.add_argument("--min-score", type=float, help="最低保留分数")
    p.add_argument("--jsonl-field", help="JSONL 中存储文本的顶层字段")
    p.add_argument("--no-near", action="store_false", dest="near_enabled", default=None, help="禁用近重复，保留精确去重")
    p.add_argument("--keep-invisible", action="store_false", dest="strip_invisible", default=None, help="保留指定零宽字符（仍删除非空白控制字符）")
    p.add_argument("--version", action="version", version=__version__)
    return p


def main(argv: list[str] | None = None) -> int:
    p = parser()
    args = p.parse_args(argv)
    try:
        settings = load_object(args.config) if args.config else {}
        names = {f.name for f in fields(Config)}
        unknown = set(settings) - names
        if unknown:
            raise ValueError("未知配置字段：" + ", ".join(sorted(unknown)))
        settings.update({name: getattr(args, name) for name in names if getattr(args, name) is not None})
        cfg = Config(**settings)
        if bool(args.script_map) != (cfg.script == "custom"):
            raise ValueError("仅 custom 模式需要且必须提供 --script-map")
        custom = load_map(args.script_map) if args.script_map else None
        words = []
        if args.sensitive_words:
            words = [s.strip() for s in args.sensitive_words.read_text(encoding="utf-8-sig").splitlines()
                     if s.strip() and not s.strip().startswith("#")]
        report = run(args.input, args.output, cfg, words, custom)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    summary = report["summary"]
    if not summary["sensitive_dictionary_size"]:
        print("提示：未启用有效敏感词词典；无命中不代表无敏感内容。", file=sys.stderr)
    print(f'完成：{summary["files"]} 个文件，{summary["input_records"]} 条记录，保留 {summary["counts"]["kept"]} 条。')
    print("处理统计：" + "，".join(f"{k}={v}" for k,v in summary["counts"].items()))
    print(f"输出目录：{args.output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
