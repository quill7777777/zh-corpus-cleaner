"""批量输入、清洗决策、可追溯报告和安全输出。"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict
import html
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Iterator, Any
import statistics

from . import __version__
from .core import Config, DedupIndex, SensitiveMatcher, normalize, quality

SUPPORTED = {".txt", ".jsonl"}
OUTPUT_NAMES = ("cleaned.txt", "cleaned.jsonl", "report.json", "report.html")


def collect_files(source: Path, output: Path) -> list[tuple[Path, str]]:
    """确定性排序；不扫描输出目录、不跟随文件符号链接。"""
    source = source.resolve()
    output = output.resolve()
    if source.is_file():
        if source.suffix.lower() not in SUPPORTED:
            raise ValueError("输入文件必须为 .txt 或 .jsonl")
        if any((output / name).resolve() == source for name in OUTPUT_NAMES):
            raise ValueError("输出不能覆盖输入文件")
        return [(source, source.name)]
    if not source.is_dir():
        raise ValueError(f"输入不存在或不是文件/目录：{source}")
    if output == source or source.is_relative_to(output):
        raise ValueError("输出目录不能等于或包含输入目录")
    return [(p, p.relative_to(source).as_posix()) 
            for p in sorted(source.rglob("*"), key=lambda p: p.relative_to(source).as_posix())
            if p.suffix.lower() in SUPPORTED and not p.is_symlink() and p.is_file()
            and not p.resolve().is_relative_to(output)]


def records(path: Path, field: str) -> Iterator[tuple[int, str | None, str | None]]:
    """逐物理行读取 UTF-8（兼容 BOM）；坏行记录错误而不中止整个文件。"""
    with path.open("rb") as f:
        for n, row in enumerate(f, 1):
            try:
                raw = row.decode("utf-8-sig" if n == 1 else "utf-8").rstrip("\r\n")
            except UnicodeDecodeError:
                yield n, None, "invalid_utf8"
                continue
            if path.suffix.lower() == ".jsonl":
                if not raw.strip():
                    yield n, "", None
                    continue
                try:
                    obj = json.loads(raw)
                except (ValueError, RecursionError):
                    yield n, None, "invalid_json"
                    continue
                if not isinstance(obj, dict) or not isinstance(obj.get(field), str):
                    yield n, None, "missing_or_nonstring_field"
                    continue
                raw = obj[field]
                try:
                    raw.encode("utf-8")
                except UnicodeEncodeError:
                    yield n, None, "invalid_unicode"
                    continue
            yield n, raw, None


def json_dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2)


def run(source: Path, output: Path, cfg: Config, words: list[str], custom_map: dict[str, str] | None = None) -> dict:
    """输出四个文件；索引按跨文件保留顺序工作。"""
    files = collect_files(source, output)
    if not files:
        raise ValueError("没有找到可处理的 .txt / .jsonl 文件")
    if cfg.script == "custom" and not custom_map:
        raise ValueError("custom 模式必须提供非空字符映射")
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    matcher = SensitiveMatcher(words, cfg, custom_map)
    dedup = DedupIndex(cfg)
    rows: list[dict] = []
    actions: Counter[str] = Counter()
    file_stats: dict[str, Counter] = defaultdict(Counter)
    changes_total: Counter[str] = Counter()
    sensitive_terms: Counter[str] = Counter()
    scores: list[float] = []
    kept_scores: list[float] = []
    flagged_records = 0
    # 先完整写入暂存目录，再替换最终文件，避免通常的处理异常留下半写文件。
    with TemporaryDirectory(prefix=".zhclean-", dir=output) as temp:
        stage = Path(temp)
        with (stage / "cleaned.txt").open("w", encoding="utf-8", newline="\n") as txt, \
             (stage / "cleaned.jsonl").open("w", encoding="utf-8", newline="\n") as jsonl:
            for path, name in files:
                file_stats[name]  # include empty files
                for line, raw, error in records(path, cfg.jsonl_field):
                    rec: dict = {"id": len(rows) + 1, "source": name, "line": line}
                    if error is not None:
                        rec.update(status="invalid", reason=error)
                    else:
                        assert raw is not None
                        cleaned, changes = normalize(raw, cfg, custom_map)
                        hits = matcher.find(cleaned)
                        score, metrics = quality(cleaned, changes, hits)
                        changes_total.update(changes)
                        sensitive_terms.update(h["word"] for h in hits)
                        flagged_records += bool(hits)
                        scores.append(score)
                        rec.update(original_length=len(raw), normalized_length=len(cleaned),
                                   changes=changes, quality_score=score, metrics=metrics, sensitive_hits=hits)
                        if not cleaned:
                            rec.update(status="empty")
                        elif hits and cfg.sensitive_action == "drop":
                            rec.update(status="sensitive_dropped")
                        elif score < cfg.min_score:
                            rec.update(status="low_quality")
                        elif (duplicate := dedup.check(cleaned)) is not None:
                            status, original, similarity = duplicate
                            rec.update(status=status, duplicate_of=original, similarity=similarity)
                        else:
                            dedup.add(cleaned, rec["id"])
                            final = matcher.mask(cleaned, hits) if hits and cfg.sensitive_action == "mask" else cleaned
                            txt.write(final + "\n")
                            jsonl.write(json.dumps({"id": rec["id"], "source": name, "line": line,
                                                   "text": final, "quality_score": score},
                                                  ensure_ascii=False, allow_nan=False) + "\n")
                            kept_scores.append(score)
                            rec.update(status="kept", output_line=len(kept_scores), 
                                       masked=bool(hits and cfg.sensitive_action == "mask"))
                    status = rec["status"]
                    actions[status] += 1
                    file_stats[name][status] += 1
                    rows.append(rec)
        counts = {k: actions[k] for k in ("kept", "empty", "invalid", "exact_duplicate", "near_duplicate", "sensitive_dropped", "low_quality")}
        report = {
            "schema_version": 1, "tool_version": __version__, "config": asdict(cfg),
            "script_note": {"keep": "未转换；保留繁简原样", "t2s-basic": "有限单字映射；非完整繁简转换",
                            "custom": "用户提供单字映射；非完整繁简转换"}[cfg.script],
            "summary": {
                "files": len(files), "input_records": len(rows), "counts": counts,
                "retention_rate": round(counts["kept"] / len(rows), 6) if rows else 0.0,
                "scored_records": len(scores),
                "mean_score_all_valid": round(statistics.mean(scores), 2) if scores else None,
                "mean_score_kept": round(statistics.mean(kept_scores), 2) if kept_scores else None,
                "flagged_records": flagged_records, "sensitive_hit_count": sum(sensitive_terms.values()),
                "sensitive_dictionary_size": len(matcher.words), "changes": dict(changes_total),
            },
            "sensitive_terms": dict(sorted(sensitive_terms.items())),
            "files": [{"source": name, "records": sum(stats.values()), "counts": dict(stats)}
                      for name, stats in file_stats.items()],
            "records": rows,
        }
        (stage / "report.json").write_text(json_dump(report) + "\n", encoding="utf-8")
        (stage / "report.html").write_text(render_html(report), encoding="utf-8")
        for name in OUTPUT_NAMES:
            if (output / name).is_dir():
                raise ValueError(f"输出位置与目录冲突：{name}")
        for name in OUTPUT_NAMES:
            (stage / name).replace(output / name)
    return report


LABELS = {"kept":"保留", "empty":"空文本", "invalid":"无效记录", "exact_duplicate":"精确重复",
          "near_duplicate":"近重复", "sensitive_dropped":"敏感词过滤", "low_quality":"低质量"}
ERRORS = {"invalid_utf8":"UTF-8 解码失败", "invalid_json":"JSON 解析失败",
          "missing_or_nonstring_field":"字段缺失或不是字符串", "invalid_unicode":"非法 Unicode 代理字符"}


def esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def render_html(report: dict) -> str:
    """离线 HTML；所有用户输入均转义，报告不嵌入语料全文。"""
    s = report["summary"]
    counts = s["counts"]
    cards = "".join(f'<div class="metric"><span>{esc(k)}</span><strong>{esc(v)}</strong></div>'
                    for k, v in (("输入记录", s["input_records"]), ("保留记录", counts["kept"]),
                                 ("保留率", f'{s["retention_rate"]:.1%}'), ("敏感词命中记录", s["flagged_records"]),
                                 ("全部有效平均分", s["mean_score_all_valid"] if s["mean_score_all_valid"] is not None else "—"),
                                 ("保留平均分", s["mean_score_kept"] if s["mean_score_kept"] is not None else "—")))
    distribution = "".join(f'<div class="stat"><span>{esc(LABELS[k])}</span><meter value="{v}" min="0" max="{max(1,s["input_records"])}"></meter><b>{v}</b></div>'
                           for k, v in counts.items())
    files = "".join(f'<tr><td>{esc(f["source"])}</td><td>{f["records"]}</td><td>{f["counts"].get("kept",0)}</td><td>{esc("；".join(LABELS[k]+":"+str(v) for k,v in f["counts"].items()))}</td></tr>'
                    for f in report["files"])
    terms = "".join(f'<tr><td>{esc(word)}</td><td>{count}</td></tr>' for word, count in report["sensitive_terms"].items())
    if not terms:
        terms = '<tr><td colspan="2">无命中（空词典亦会得到无命中）</td></tr>'
    rows = []
    for r in report["records"]:
        hits = "；".join(f'{h["word"]} [{h["start"]},{h["end"]})' for h in r.get("sensitive_hits", []))
        details = []
        if r.get("duplicate_of"):
            details.append(f'重复来源 #{r["duplicate_of"]}；相似度 {r["similarity"]:.4f}')
        if r.get("reason"):
            details.append(ERRORS.get(r["reason"], r["reason"]))
        if r.get("masked"):
            details.append("已掩码")
        penalties = r.get("metrics", {}).get("penalties", {})
        details.extend(f"{k} −{v:g}" for k, v in penalties.items() if v)
        changed = "；".join(f"{k}:{v}" for k,v in r.get("changes",{}).items() if v)
        rows.append(f'<tr><td>{r["id"]}</td><td>{esc(r["source"])}:{r["line"]}</td>'
                    f'<td><span class="status {r["status"]}">{esc(LABELS[r["status"]])}</span></td>'
                    f'<td>{esc(r.get("quality_score","—"))}</td><td>{esc(changed or "—")}</td>'
                    f'<td>{esc(hits or "—")}</td><td>{esc("；".join(details) or "—")}</td></tr>')
    config = esc(json_dump(report["config"]))
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>中文语料质量报告</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f2f5f4;color:#19302c;font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif}}main{{max-width:1300px;margin:auto;padding:32px 20px}}header{{border-bottom:2px solid #16594d;padding-bottom:20px}}h1{{font-size:32px;line-height:1.2;margin:0 0 8px}}h2{{font-size:19px;margin:0 0 12px}}p{{margin:6px 0;color:#48605a}}.metrics{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:20px 0}}.metric,section{{background:white;border:1px solid #d6e2de;border-radius:9px;padding:16px}}.metric span{{display:block;color:#4a625c}}.metric strong{{font-size:25px;font-variant-numeric:tabular-nums}}section{{margin:15px 0}}.stat{{display:grid;grid-template-columns:110px 1fr 48px;align-items:center;gap:12px;margin:6px 0}}meter{{width:100%;height:18px;accent-color:#246956}}.scroll{{overflow-x:auto}}table{{border-collapse:collapse;width:100%;text-align:left}}td,th{{padding:9px;border-bottom:1px solid #e0e9e6;vertical-align:top;overflow-wrap:anywhere}}th{{background:#edf4f1;white-space:nowrap}}.status{{font-weight:600;white-space:nowrap;color:#8b4d15}}.kept{{color:#166145}}pre{{white-space:pre-wrap;overflow-wrap:anywhere}}details summary{{cursor:pointer;font-weight:600}}footer{{color:#48605a;margin-top:20px}}
</style></head><body><main><header><h1>中文语料质量报告</h1><p>清洗决策与逐行证据 · {s["files"]} 个文件 · 版本 {esc(report["tool_version"])}</p></header>
<div class="metrics">{cards}</div>
<section><h2>处理结果分布</h2>{distribution}</section>
<section><h2>文件汇总</h2><div class="scroll"><table><thead><tr><th>来源</th><th>记录</th><th>保留</th><th>处理结果</th></tr></thead><tbody>{files}</tbody></table></div></section>
<section><h2>敏感词命中统计</h2><p>字典条目：{s["sensitive_dictionary_size"]}，命中次数：{s["sensitive_hit_count"]}。此结果不是内容合规判定。</p><div class="scroll"><table><thead><tr><th>词项</th><th>命中次数</th></tr></thead><tbody>{terms}</tbody></table></div></section>
<section><h2>逐记录证据</h2><p>字符偏移从 0 开始，右端不含，基于规范化且未掩码文本。评分在过滤之前计算。</p><div class="scroll"><table><thead><tr><th>ID</th><th>文件:行号</th><th>决策</th><th>分数</th><th>变换统计</th><th>敏感词</th><th>说明 / 扣分</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div></section>
<section><details><summary>配置与方法</summary><p>{esc(report["script_note"])}</p><p>近重复基于字符二元组集合的 Jaccard 相似度。分数只为启发式质量指标。</p><pre>{config}</pre></details></section><footer>报告采用本地数据生成，无网络请求；不包含原始语料全文，但含文件名和匹配词。</footer></main></body></html>"""
