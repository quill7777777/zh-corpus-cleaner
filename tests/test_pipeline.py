"""文件处理、报告和真实 CLI 集成测试。"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from zhclean.core import Config
from zhclean.pipeline import run, collect_files, OUTPUT_NAMES
from zhclean.__main__ import load_map

ROOT = Path(__file__).resolve().parents[1]


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.source = self.base / "input"
        self.source.mkdir()
        self.out = self.base / "output"

    def write(self, name, text):
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_batch_order_cross_file_and_bad_rows(self):
        self.write("a.txt", "\ufeffＡＢＣ，中文。\n\n")
        self.write("b.jsonl", '{"text":"ABC,中文."}\n{"text":9}\n{bad}\n{"text":"下一条正常中文记录"}\n{"text":"\\ud800"}\n')
        (self.source / "c.txt").write_bytes(b"\xff\n" + "正常中文后续记录\n".encode())
        result = run(self.source, self.out, Config(), [])
        self.assertEqual(result["summary"]["counts"], dict(kept=3, empty=1, invalid=4,
                         exact_duplicate=1, near_duplicate=0, sensitive_dropped=0, low_quality=0))
        duplicate = result["records"][2]
        self.assertEqual(duplicate["duplicate_of"], 1)
        self.assertEqual(duplicate["source"], "b.jsonl")
        self.assertEqual(sum(result["summary"]["counts"].values()), result["summary"]["input_records"])
        self.assertEqual(len((self.out / "cleaned.txt").read_text().splitlines()), 3)
        for name in OUTPUT_NAMES:
            self.assertTrue((self.out / name).is_file())

    def test_actions_mask_drop_flag(self):
        self.write("x.txt", "这是模拟敏感词以及其他中文内容\n")
        for action, count, expected in [("flag", 1, "模拟敏感词"), ("mask", 1, "*****"), ("drop", 0, "")]:
            with self.subTest(action=action):
                r = run(self.source, self.out, Config(sensitive_action=action), ["模拟敏感词"])
                self.assertEqual(r["summary"]["counts"]["kept"], count)
                self.assertEqual(r["summary"]["flagged_records"], 1)
                text = (self.out / "cleaned.txt").read_text()
                self.assertIn(expected, text)
                if action != "flag":
                    self.assertNotIn("模拟敏感词", text)
                if action == "drop":
                    self.assertEqual(text, "")

    def test_quality_threshold_before_dedup(self):
        self.write("x.txt", "!!!\n!!!\n正常中文记录质量很好\n")
        r = run(self.source, self.out, Config(min_score=50), [])
        self.assertEqual(r["summary"]["counts"]["low_quality"], 2)
        self.assertEqual(r["summary"]["counts"]["kept"], 1)
        self.assertEqual(r["summary"]["counts"]["exact_duplicate"], 0)

    def test_output_inside_input_not_rescanned(self):
        self.write("x.txt", "这是中文数据集内容\n")
        nested = self.source / "result"
        for _ in range(2):
            r = run(self.source, nested, Config(), [])
            self.assertEqual(r["summary"]["input_records"], 1)

    def test_refuse_input_overwrite(self):
        p = self.write("cleaned.txt", "安全")
        with self.assertRaises(ValueError):
            collect_files(p, self.source)
        with self.assertRaises(ValueError):
            collect_files(self.source, self.source)
        self.assertEqual(p.read_text(), "安全")

    def test_html_escape_and_json_output(self):
        self.write("a&b.txt", "<script>alert(1)</script>中文\n")
        r = run(self.source, self.out, Config(), ["<script>"])
        html = (self.out / "report.html").read_text()
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("a&amp;b.txt", html)
        self.assertEqual(json.loads((self.out / "report.json").read_text()), r)

    def test_empty_file(self):
        self.write("empty.txt", "")
        r = run(self.source, self.out, Config(), [])
        self.assertEqual(r["summary"]["input_records"], 0)
        self.assertIsNone(r["summary"]["mean_score_all_valid"])
        self.assertEqual(r["files"][0]["records"], 0)

    def test_custom_map_validation(self):
        p = self.write("map.json", '{"學":"学"}')
        self.assertEqual(load_map(p), {"學": "学"})
        p.write_text('{"學":"\\n"}')
        with self.assertRaises(ValueError):
            load_map(p)

    def test_jsonl_custom_field_and_internal_newline(self):
        self.write("x.jsonl", '{"content":"测试\\n多行记录"}\n')
        r = run(self.source, self.out, Config(jsonl_field="content"), [])
        self.assertEqual(r["summary"]["counts"]["kept"], 1)
        output = json.loads((self.out / "cleaned.jsonl").read_text())
        self.assertEqual(output["text"], "测试 多行记录")
        self.assertEqual(output["line"], 1)

    def test_cli_sample_and_error(self):
        cmd = [sys.executable, "-m", "zhclean", str(ROOT / "samples/input"),
               "-o", str(self.out), "--config", str(ROOT / "samples/config/default.json"),
               "--sensitive-words", str(ROOT / "samples/config/words.txt")]
        p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        report = json.loads((self.out / "report.json").read_text())
        self.assertGreater(report["summary"]["counts"]["near_duplicate"], 0)
        self.assertGreater(report["summary"]["counts"]["exact_duplicate"], 0)
        self.assertGreater(report["summary"]["counts"]["invalid"], 0)
        self.assertGreater(report["summary"]["counts"]["low_quality"], 0)
        self.assertGreater(report["summary"]["flagged_records"], 0)
        self.assertNotIn("模拟禁词", (self.out / "cleaned.txt").read_text())
        bad = subprocess.run(cmd + ["--near-threshold", "2"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)
        self.assertIn("错误", bad.stderr)
