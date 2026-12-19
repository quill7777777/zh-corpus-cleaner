"""核心算法回归测试。"""
import unittest
from zhclean.core import Config, normalize, SensitiveMatcher, quality, DedupIndex, shingles


class NormalizeTests(unittest.TestCase):
    def test_width_and_punctuation(self):
        result, changes = normalize("　ＡＢＣ１２３，中文。「你好」！　", Config())
        self.assertEqual(result, 'ABC123,中文."你好"!')
        self.assertEqual(changes["width_changed"], 10)
        self.assertEqual(changes["punct_changed"], 3)

    def test_selective_width(self):
        self.assertEqual(normalize("　Ａ，①㍿ Ⅳ", Config(punctuation="keep"))[0], "A，①㍿ Ⅳ")

    def test_nfc_whitespace_and_control(self):
        text, changes = normalize("e\u0301\t\n\x00\u200b中文", Config())
        self.assertEqual(text, "é 中文")
        self.assertEqual(changes["removed_control"], 2)
        self.assertEqual(changes["nfc_changed"], 1)

    def test_keep_invisible(self):
        self.assertEqual(normalize("a\u200db", Config(strip_invisible=False))[0], "a\u200db")

    def test_script_modes(self):
        raw = "臺灣學習資源與實驗數據"
        self.assertEqual(normalize(raw, Config())[0], raw)
        self.assertEqual(normalize(raw, Config(script="t2s-basic"))[0], "台湾学习资源与实验数据")
        self.assertEqual(normalize(raw, Config(script="custom"), {"學": "学"})[0], "臺灣学習資源與實驗數據")

    def test_idempotent_default(self):
        cfg = Config()
        text, _ = normalize("　Ａ，中文。\n\u200b", cfg)
        self.assertEqual(normalize(text, cfg)[0], text)


class SensitiveTests(unittest.TestCase):
    def test_overlapping(self):
        m = SensitiveMatcher(["测试词", "试词", "测试词"], Config())
        self.assertEqual(len(m.words), 2)
        hits = m.find("一个测试词")
        self.assertEqual([(h["word"], h["start"], h["end"]) for h in hits],
                         [("测试词", 2, 5), ("试词", 3, 5)])
        self.assertEqual(m.mask("一个测试词", hits), "一个***")

    def test_normalized_ascii(self):
        cfg = Config()
        m = SensitiveMatcher(["ＴＥＳＴ", "test"], cfg)
        self.assertEqual(len(m.words), 1)
        self.assertEqual(m.find("你好TeSt")[0]["start"], 2)

    def test_dictionary_script(self):
        cfg = Config(script="t2s-basic")
        m = SensitiveMatcher(["學習"], cfg)
        self.assertEqual(m.find("学习")[0]["word"], "学习")

    def test_empty_dictionary(self):
        self.assertEqual(SensitiveMatcher([], Config()).find("中文"), [])


class QualityTests(unittest.TestCase):
    def test_perfect(self):
        score, data = quality("正常中文语料质量评估", {}, [])
        self.assertEqual(score, 100)
        self.assertEqual(data["han_ratio"], 1)

    def test_penalties_and_bounds(self):
        score, metrics = quality("aaaaaa!!!", {"removed_control": 2}, [{"word": "a"}])
        self.assertGreaterEqual(score, 0)
        self.assertLess(score, 100)
        self.assertEqual(metrics["penalties"]["control_chars"], 10)
        self.assertEqual(metrics["penalties"]["sensitive"], 10)
        self.assertEqual(metrics["repeat_excess"], 3)

    def test_empty_and_symbols(self):
        self.assertEqual(quality("", {}, [])[0], 0)
        self.assertEqual(quality("!!!", {}, [])[0], 10)

    def test_han_extension(self):
        self.assertEqual(quality("𠀀中", {}, [])[1]["han"], 2)


class DedupTests(unittest.TestCase):
    def test_exact_and_near(self):
        idx = DedupIndex(Config())
        text = "本研究采用严格的实验流程记录每轮模型训练结果与误差分布。"
        idx.add(text, 1)
        self.assertEqual(idx.check(text), ("exact_duplicate", 1, 1.0))
        result = idx.check(text.replace("与", "和"))
        self.assertIsNotNone(result)
        self.assertEqual(result[:2], ("near_duplicate", 1))
        self.assertGreaterEqual(result[2], 0.82)
        self.assertIsNone(idx.check("春天的花园景色宜人鸟儿鸣叫"))

    def test_min_length_and_off(self):
        idx = DedupIndex(Config(near_min_chars=10))
        idx.add("中文文本", 1)
        self.assertIsNone(idx.check("中文文本!"))
        disabled = DedupIndex(Config(near_enabled=False))
        disabled.add("非常长的中文文本用于验证禁用功能", 2)
        self.assertIsNone(disabled.check("非常长的中文文本用于验证禁用功能!"))
        self.assertEqual(disabled.check("非常长的中文文本用于验证禁用功能")[1], 2)

    def test_shingles_and_ties(self):
        self.assertEqual(shingles("甲，乙 丙")[1], frozenset({"甲乙", "乙丙"}))
        idx = DedupIndex(Config(near_min_chars=2, near_threshold=1))
        idx.add("甲乙丙", 3)
        idx.add("甲乙丙!", 2)
        self.assertEqual(idx.check("甲乙丙。"), ("near_duplicate", 2, 1.0))

    def test_index_matches_bruteforce(self):
        import random
        rng = random.Random(42)
        cfg = Config(near_threshold=.35, near_min_chars=2)
        idx = DedupIndex(cfg)
        corpus = ["".join(rng.choices("甲乙丙丁戊己庚辛", k=12)) for _ in range(60)]
        for i, doc in enumerate(corpus, 1):
            idx.add(doc, i)
        for _ in range(40):
            target = "".join(rng.choices("甲乙丙丁戊己庚辛", k=12))
            grams = shingles(target)[1]
            candidates = []
            for i, doc in enumerate(corpus, 1):
                gram2 = shingles(doc)[1]
                sim = len(grams & gram2) / len(grams | gram2)
                if sim >= cfg.near_threshold:
                    candidates.append((i, sim))
            expected = min(candidates, key=lambda x: (-x[1], x[0])) if candidates else None
            result = idx.check(target)
            self.assertEqual(None if not result else (result[1], result[2]),
                             None if not expected else (expected[0], round(expected[1], 6)))


class ConfigTests(unittest.TestCase):
    def test_invalid_configs(self):
        for kwargs in [{"near_threshold":0},{"near_threshold":float("nan")},{"min_score":101},
                       {"near_enabled":"false"},{"script":"wrong"},{"near_min_chars":1},
                       {"jsonl_field":""},{"strip_invisible":1}]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                Config(**kwargs)
