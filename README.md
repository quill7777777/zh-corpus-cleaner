# 中文语料清洗工具 zh-corpus-cleaner v1.0.0

> 我清洗中文语料用它：全角/繁简、重复与近重复、敏感词、坏 JSONL 和非法 UTF-8 容错，输出清洗结果和报告。纯标准库离线跑。
>
> 我在本地跑通了 29 个测试（`python -m unittest discover -s tests -v`，scholarpdf 需先 `pip install -r requirements.txt`）。觉得有用麻烦点个 Star ⭐，这是我继续做下去的动力；有问题直接开 Issue。


一个面向中文科研语料、标注数据预处理和 LLM 数据准备的**离线命令行工具**。
Python 3.10+，仅使用标准库，无需 pip、模型、联网、API Key。MIT 许可证。

## 1. 快速运行

解压 ZIP，在含有本 README 的项目根目录打开终端：

```bash
python -m zhclean samples/input -o output --config samples/config/default.json --sensitive-words samples/config/words.txt
```

如果系统的 Python 3 命令为 `python3`，将命令中的 `python` 替换为 `python3`。Windows 同样可使用 `py -3`。

用自己的语料：

```bash
python -m zhclean corpus -o results --sensitive-words my_words.txt
python -m zhclean corpus.jsonl -o results2 --jsonl-field content --near-threshold 0.9 --sensitive-action mask
python -m zhclean corpus -o results3 --script custom --script-map samples/config/custom-map.json
python -m zhclean --help
```

输入支持：

- TXT：每个物理行是一条记录，空行也计入统计。UTF-8，兼容文件头 BOM。
- JSONL：每行一个 JSON 对象，默认读取顶层字符串字段 `text`；通过 `--jsonl-field` 指定其他字段。其他字段不会写入输出。
- 目录：递归处理扩展名为 .txt / .jsonl 的普通文件，按相对路径排序，再按物理行号处理。跨文件共用去重索引；忽略输出目录和符号链接文件。
- 不是 UTF-8、非法 JSON、字段缺失/非字符串、非法 Unicode 代理字符：记为 invalid 并继续读取后续行。目录不存在、不可读文件、配置错误、无支持文件等异常退出码 2；正常完成退出码 0。
- 将词典和配置放在输入目录之外，避免词典 TXT 被当作语料。输出目录须不同于输入目录且不能为其祖先；允许位于输入目录内（不会重新扫描）。重复运行会覆盖输出四个固定文件。

## 2. 清洗规则与处理顺序

1. NFC 规范化；将 U+FF01–FF5E 全角 ASCII 和 U+3000 全角空格折叠为半角。不会执行全量 NFKC，以免改变圈号、罗马数字等语义。
2. 删除非空白 Cc 控制字符；默认删除指定零宽、BOM、软连字符、双向文字控制等隐形字符（参见 core.py 的 INVISIBLES）。空白串折叠为一个 ASCII 空格，移除头尾空白。保留隐形字符可设 `--keep-invisible`，用于需 ZWJ 的 emoji 等情况。
3. 标点：默认 ascii，将常见中文标点（句号、顿号、引号、括号，以及全角 ASCII 标点）规范成 ASCII；不会强制汉字文本变成中文标点。keep 模式保留 Unicode 标点字符，包括全角标点，同时仍折叠全角字母、数字、空格等。不会处理全部 Unicode 标点或自动判断语境；顿号/逗号、引号方向可能丢失信息。
4. **繁简转换占位及扩展**：默认 keep 不转换；t2s-basic 为内置有限单字表（约 100 项），只覆盖部分常见字；custom 支持用户维护的 UTF-8 JSON 单字符到单字符映射，例如 `{"學":"学","習":"习"}`。不是完整的 OpenCC 替代，不做词组级转换、语境判断或地区词汇转换；非映射字符保持原样。无法可靠区分繁简的多义字需要人工校审。自定义映射不允许空白或控制字符，格式见示例。
5. 根据同一规范化规则处理词典，做字典树字面匹配（ASCII 字母大小写不敏感）。词典 UTF-8，一行一词；空行、# 开头注释忽略。重叠词项均记录，重复词项去重。不自动加载任何敏感词表；示例词仅为合成测试用例。检测动作：flag 保留并报告（默认）；mask 用等长星号覆盖匹配字符；drop 丢弃整条记录。JSON 报告包含词项与字符偏移，HTML 同样可见。偏移为规范化、未掩码文本 Unicode 字符索引，0 起始、右端不含。
6. 计算质量分、过滤空文本、按敏感词 drop 策略过滤、低于 min_score 的记录过滤。
7. 对剩余记录先精确去重，再近重复。只与此前已保留的记录比较。去重基于未掩码规范化文本；保留首条代表记录，即使后续质量分更高也不会替换。最后才做 mask 并输出。因此不同原文掩码后可能变为相同文本。

### 近重复算法

精确重复：规范化字符串完全相等，不折叠剩余大小写。
近重复：去掉 Unicode 标点类别 P 和空白，折叠 ASCII 大写，抽取相邻字符二元组的**集合**。对 A、B 的二元组集合计算：

```text
J(A,B) = |A ∩ B| / |A ∪ B|
```

默认阈值 0.82（包含边界），两条记录均需至少 10 个去标点、空白后的字符。倒排索引从共享二元组召回候选，计算真实交并比，不用概率近似。若多条匹配，选择相似度最高者，平局按最早 ID。禁用近重复 `--no-near` 不会禁用精确去重。

这是词面相似，不是语义相似：改写/同义替换可能漏检，相似模板或二元组顺序改变可能误匹配；集合会忽略重复频率。同一链条的 A≈B、B≈C 不代表 A≈C；已删除 B 不进入索引。不建议直接将去重结果视为语义独立样本。

### 质量分（启发式、可解释）

满分 100，空文本为 0；否则为 max(0, 100 - 下列扣分总和)，保留两位小数。所有指标基于规范化文本，敏感词及删除控制字符数纳入惩罚。n 为字母/数字类字符数（Python isalnum，含汉字），h 为其中统一/兼容汉字数，无字母数字时 h/n=0。

| 扣分项 | 定义 |
|---|---|
| short | max(0, 20 × (1 - n / 8)) |
| low_han_ratio | 30 × (1 - h/n) |
| repeated_chars | min(20, 3 × 连续相同字符超过 3 个的超额总数) |
| control_chars | min(20, 5 × (删除控制/隐形字符数 + 清洗后 Cc/Cs/Co/Cn/Cf 字符数)) |
| sensitive | min(30, 10 × 敏感词命中次数，包括重叠) |
| no_alnum | n=0 时扣 40，否则 0 |

分数并非语言模型、医学/法律合规或事实准确性评分。短句、英文代码、公式、混合语言、专名或 emoji 可能被误判；默认 min_score=0 不按分数丢弃。建议先看逐条报告再设过滤阈值。

## 3. 配置

JSON 配置对象字段如下（CLI 参数覆盖 JSON 中对应字段；未填使用默认）：

| 字段 | 默认 | 说明 |
|---|---|---|
| punctuation | ascii | ascii / keep |
| script | keep | keep / t2s-basic / custom |
| near_threshold | 0.82 | (0, 1] |
| near_min_chars | 10 | 整数 >=2 |
| near_enabled | true | 是否启用近重复 |
| sensitive_action | flag | flag / mask / drop |
| min_score | 0 | [0, 100] |
| jsonl_field | text | 顶层文本字段 |
| strip_invisible | true | 删除指定隐形字符 |

敏感词表及自定义繁简表通过 CLI 文件参数提供；custom 模式必须提供 `--script-map`，其他模式禁止该参数。

## 4. 输出文件

| 文件 | 内容 |
|---|---|
| cleaned.txt | 每行一条保留的清洗后文本，UTF-8 |
| cleaned.jsonl | 每行 JSON，包含原记录 id、source、line、text、quality_score |
| report.json | schema_version、配置、汇总、按文件统计、敏感词词频、逐记录证据 |
| report.html | 自包含离线中文报告；浏览器直接打开，无 JS、无网络资源 |

`report.json.records` 每条有 ID、相对路径、行号及唯一 status：
kept / empty / invalid / sensitive_dropped / low_quality / exact_duplicate / near_duplicate。
有效输入记录还包含长度、清洗变换计数、质量度量、扣分明细和敏感词命中位置。重复记录附 duplicate_of（已保留记录 ID）和 similarity；保留记录附 output_line（1 起始）和 masked。
所有状态计数之和等于输入总记录数；保留率分母包含空行与坏行。全部有效平均分包含空行（记 0）与后续过滤记录，不包含 invalid；保留平均分只统计保留记录的过滤前分数。无记录时均值为 null。变换字段 width_changed、punct_changed、script_changed、removed_control 计字符数；nfc_changed、whitespace_changed 是每记录是否发生变化的 0/1 指示值。ASCII 标点折叠可能计入 width_changed，不会重复计入 punct_changed。

报告不包含完整原文，但包含文件名、匹配词、行号和偏移，仍需妥善保管。mask 不保证匿名化；不检测词典外的隐私、同音变形、拆字、跨行内容、语法或语境。

## 5. 测试与样本

```bash
python -m unittest discover -s tests -v
```

samples/input 包含中英文、全角、繁简、重复/近重复、敏感词命中、空行、控制字符及故意损坏的 JSONL 和 UTF-8 记录（c.txt 内有非法 UTF-8 字节），用于测试容错；不是实际敏感内容数据集。
samples/config 中有配置、测试词表及自定义映射。
samples/expected 中含由上述快速运行命令**真实生成**的四个结果文件（输出目录改成 samples/expected），可先打开 report.html 查看。
TEST-RESULTS.txt 为交付时真实测试运行记录。

## 6. 项目结构

```text
zh-corpus-cleaner/
├── zhclean/
│   ├── __init__.py
│   ├── __main__.py    # CLI、配置与词表加载
│   ├── core.py        # 规范化、匹配、评分、去重
│   └── pipeline.py    # 批量处理、输出、HTML 报告
├── tests/             # unittest 单元与集成测试
├── samples/
│   ├── input/
│   ├── config/
│   └── expected/
├── README.md
├── TEST-RESULTS.txt
└── LICENSE
```

## 7. 规模与限制

逐行读取文本以降低输入占用，但保留索引、分数和逐行报告驻内存；报告 HTML 也包含所有记录。近重复倒排索引在高度相似的大语料中可能退化，适合中小规模离线清洗。对数百万记录，建议分片、使用外部持久化索引、改为流式报告；分片会改变全局去重效果。对超长单行文本、巨大敏感词表或大批量数据请先用小样本测量资源。输出先写临时目录后逐个替换，避免通常的处理失败留下半写文件；四个文件并非一个跨文件原子事务。没有并发写同一输出目录的保证。

许可：MIT。工具不上传语料，不调用网络服务。
