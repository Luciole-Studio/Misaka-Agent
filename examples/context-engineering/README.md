# 上下文工程的九项研究任务

`tasks.json` 是运行入口。每项有稳定编号、题目、发给模型的 `prompt`、独立评阅用的 `anchors` 和来源目录。模型接收题面、来源说明和各材料，不接收 `anchors`。同一来源可以含多项可读文本，例如原始数据表、codebook 和期刊表格转录。应分别索引，以便研究者按需要调取。

固定资料位于开发基线工作区旁的 `evidence/materials/01` 至 `09`，清单内 `local_files` 均以 `materials` 为根。各来源注明原网址。网站的文本提取与网页原件分别标记，文档索引重新分页时应以章、幕、条、原 PDF 页或具名 OCR 区块作稳定位置。

| 题号 | 材料 | 独立核对重点 |
|---|---|---|
| 01 | 《玩偶之家》三幕和《娜拉走後怎樣》 | 说话者、终场顺序、反例是否改变解释 |
| 02 | 《史记》卷48和《汉书》卷31的繁体底本 | 同段异文、人物归属、重文的证据边界 |
| 03 | Élysée 所刊1789年宣言法文和英文版 | 第3、6条，官方措辞与自拟译文 |
| 04 | 1906年4月18日至22日六张首版 | 报名、日期、发电地、来源依赖、原图与 OCR |
| 05 | Courtland Cox、C. T. Vivian 完整访谈 | 原 PDF 页、访员与受访者、可重复的反例编码 |
| 06 | 国发〔2005〕43号与〔2015〕67号 | 待遇对象、分担比例、实施学期与落实证据 |
| 07 | 2010年第六次人口普查第1号及2020年第七次第5号公报 | 全国分母、省际可比性、百分比与百分点 |
| 08 | Card–Krueger 原始门店数据与1994年原刊 | 按 codebook 拆列、两期完整样本、表3不同估计口径 |
| 09 | 1994 AER 原研究、1995 NBER W5224、2000 AER Reply | 比较电话调查、企业工资单和行政数据，注明所读版本 |

`prepare_materials.py 材料根目录 [题号 ...]` 从已保留的原件重建相应文本，使用 lxml 和 Poppler。W5224 的旧文本层无法阅读，脚本通过 Poppler 和 Tesseract 对扫描的38页逐页做 OCR，并按原 PDF 页保存。报纸则直接采用 LOC 提供的 ALTO，按原区块分行；原版 JP2 与 XML 均可回查。纸面表3的州别数值位于 `08/table3-state-facsimile.txt`，已经与印刷第780页图像核对。`recompute_fastfood.py 材料根目录/08/njmin.zip [--output 输出.json]` 仅用 Python 标准库独立从原 ZIP 计算两种就业差分。

古籍转录保留维基文库来源；《玩偶之家》保留 Gutenberg 原件。1906年报纸由 LOC 馆藏公开。民权口述史馆藏向研究开放，复制及公开再利用仍依馆藏权利说明。期刊论文和作者网站数据用于本次获准的研究评测，成稿引用所读版本和页码。原件集中保存在研究工作区；正式小清单不内嵌这些正文。[口述资料馆藏说明](https://findingaids.loc.gov/repositories/3/resources/231)

## 从原件复跑

从项目根目录运行。原始材料、付费研究输出与本地模型配置各自保存在工作树外。下文 `$archive` 指向已授权的旧研究档案，其中有 `materials`、`acquisition` 和 `live`。`$out` 是本次实验的新目录，`$py` 指向已安装项目依赖的解释器。重建原始文本会写入指定材料目录，先为派生版本选用单独目录。

```powershell
$materials = Join-Path $archive 'materials'
$examples = 'examples/context-engineering'
& $py -B "$examples/recompute_fastfood.py" "$materials/08/njmin.zip" --output "$out/08-recomputed.json"
& $py -B "$examples/replay_checkpoints.py" --study "$archive/live/09-research" --out "$out/checkpoints.json"
& $py -B "$examples/run_newspaper_replay.py" --study "$archive/live/04-archive" --out "$out/replay-estimate" --counter estimate
& $py -B "$examples/run_newspaper_replay.py" --study "$archive/live/04-archive" --out "$out/replay-encoded" --counter cl100k_base
```

两组离线回放分别固定字符估算和本地已缓存的 `cl100k_base`。冷启动时分词器可能稍后才载入，前后改用不同计数器会改变压缩时点。离线回放不产生服务商缓存或计费用量。`replay_checkpoints.py` 从首轮报告与会话文件按会话、条目关联，分别列出可纠正、仍有差异和来源不足的窗口。

- **01–03。** `01/ibsen-mirror.txt` 即 Gutenberg #2542 镜像原文件。鲁迅、两部史书和 Élysée 法英两页均已保存源 HTML。古籍转换会保留正文段落、章标题以及引文块；宣言取载有全部17条的正文区块。各阅读件沿用相应原件文件名，扩展名为 `.txt`。
- **04。** 在 `tasks.json` 每篇 LOC `url` 后追加 `&fo=json` 得到已留存的逐页目录 JSON。JSON 的 `page` 中 `image/jp2` 指向原扫描、`text/xml` 指向原 ALTO，两者保存在同名 `.jp2` 与 `.xml`；脚本直接从 XML 的 TextBlock/TextLine/String 生成标有区块号的 `.txt`。原图可用支持 JPEG 2000 的阅读器打开；独立校读4月20日电头时按第9个 TextBlock 的坐标裁出原版，结果在 `../evidence/evaluation/04-herald-dateline.png`（相对 `checkout` 根）。
- **05。** `05/cox.pdf` 和 `05/vivian.pdf` 是 LOC 托管的完整访谈，直链在清单中。脚本用 `pdftotext -layout`，每页前置 `[PDF page n]`。文档工具之后的重新分页不会改变这个原始页标。
- **06–07。** 2005年政策和2020年公报保留原 HTML。2015年教育部、2010年国家统计局的直连 HTML 未取得，保存了正式网址、标题和 Tavily 返回的 `raw_content` 至 `.source.json`。脚本从两份原始返回生成阅读件，2015年只截取正文到完整落款。另保留 [全国学生资助管理中心转载的完整原网页](https://www.xszz.edu.cn/n39/n57/c6750/content.html) 为 `06/policy-2015-host-mirror.html`。2010年第一号公报的年龄构成段完整，开篇时点句在其国家统计局提取件中有缺文。[国家统计局同一公报栏目页](https://www.stats.gov.cn/sj/tjgb/rkpcgb/qgrkpcgb/202302/t20230206_1901997.html)
- **08。** 原 ZIP 的 codebook 以 CP437 解码，`public.dat` 本身按固定列宽读取，`public-table.txt` 只增加列名并改为制表符分隔。复算脚本重新从 ZIP 读取原定宽行，绕开该制表符文件。表3原图用 `pdftoppm -r 145 -f 9 -l 9 -singlefile -png` 从1994年 PDF 渲染，原图保存在 `acquisition/ck-1994-table3.png`。表内数值属于图像层，五行三列及括号内标准误的人工逐格转录保存在 `08/table3-state-facsimile.txt`。可用同一命令和原 PDF 复核转录，脚本不会用复算结果改写刊表。[1994年原刊PDF](https://davidcard.berkeley.edu/papers/njmin-aer.pdf)
- **09。** 1994原文来自作者网站，2000年 Reply 为 Stanford 存档的正式期刊PDF。2000年 AER Comment 在出版者入口返回 HTML 提示，已另存 `acquisition/aea-comment-publisher-access.html`；实际批评材料使用 NBER W5224（1995年8月），正文、表、附录均可查。W5224 原PDF的旧检索层出现反字乱码，脚本直接渲染扫描并做 OCR，中间页文本留在 `acquisition/ocr-w5224`；疑义应核对原PDF。该工作稿和2000刊本的数值不可跨版本挪用。[NBER W5224](https://www.nber.org/papers/w5224) · [2000年 Comment 题录](https://doi.org/10.1257/aer.90.5.1362) · [2000年 Reply 题录](https://doi.org/10.1257/aer.90.5.1397)

### 08 调查包复算

用原始调查包、编码本和制表文件在本地核对计量定义，按原列位置逐行核对参与计算的字段，再输出两州分期均值、配对变化和停业处理的敏感性比较。此命令不调用模型。

```powershell
& $py -B "$examples/employment_tool.py" "$materials/08" "$materials/08/njmin.zip"
```

默认研究工具沿用自选参数。若允许该研究使用调查包，给 `run_studies.py` 增加 `--survey-archive "$materials/08/njmin.zip"`。此时第 08 题的 `employment_means(source_policy="survey")` 可一次返回 `check.sas` 的原始公式、计算及重跑命令。复算使用识别到的两期公式，不执行 SAS 文件。原表和编码本不匹配时会拒绝使用调查包。对照实验需单列这项新增来源。

## 真实线路复验

以下命令会向 Westlake DeepSeek Flash 发送模型请求。授权和额度独立于离线回放。使用环境变量 `MISAKA_WESTLAKE_API_KEY` 提供凭据。先确认试验材料可以发往该服务，工作目录与个人会话隔离。

```powershell
& $py -B "$examples/run_prefix_pairs.py" --out "$out/pairs" --pairs 4 --live
& $py -B "$examples/run_studies.py" --materials $materials --out "$out/online" --tasks 01 02 03 04 05 06 07 08 09 --jobs 1
& $py -B "$examples/run_reading_case.py" --materials $materials --out "$out/online/01-reading"
& $py -B "$examples/run_newspaper_archive.py" --materials "$materials/04" --out "$out/online/04-archive" --prepare
& $py -B "$examples/run_newspaper_archive.py" --materials "$materials/04" --out "$out/online/04-archive"
& $py -B "$examples/run_summary_pairs.py" --pages "$out/online/04-archive/pages" --out "$out/summary-pairs" --live
& $py -B "$examples/export_requests.py" $out --live online
```

- 前缀对照按五次装配组成一组，旧模式交替发送两种首条摘要，修复组调用实际来源校正逻辑。定长合成材料采用独立缓存前缀，组间交换发送顺序。比较命中时单列第一次请求。`--resume` 只接续完整配对后的下一组。
- 标准任务遇到 HTTP 429 时，保留原目录，降低并发，追加 `--resume-rate-limited` 并仅指定失败题号。报刊使用 `--phase 1` 或 `--phase 2` 指定原阶段。只重发未执行工具的失败请求，已有检索成果时沿原会话继续。`--review` 接收按题号索引的 JSON 复核意见，修订稿单独保存。首次作答和复核后分数分别计算。
- 报刊的 `--prepare` 需要国会图书馆的公开版面。可复用同版本的 `pages/catalog.json` 和其中的 `text_file`，避免重新下载。共读遇到一条分支失败时，用相同参数重开，脚本会保留已经交付的另一条读法。
- 摘要对照按两种顺序给相同材料设置 60 秒和 120 秒总时限，比较首段内容、回退级别、原文恢复和实际回执。请求缺回执时费用未知。单次研究可用 `LCM_SUMMARY_TIMEOUT_MS` 选择毫秒数。
- 完整的多角色研究另用原生 `misaka research`、`misaka trace show ID --json` 与 `misaka usage --run ID`，单独检查评审、修订和结算。`09-standard` 只是一份单会话作答。`export_requests.py` 读取对应的研究目录，要求 `09-research/input.json` 含运行 ID。

## 第三轮研究模式和证据核验

先在仓库根运行 `bash examples/context-engineering/run_research_validation.sh`。用 `PYTHON` 指向安装了开发依赖的解释器。脚本会打印本轮全新的临时目录，保存 JUnit XML。Windows 上也可从 Git Bash 运行。完整研究实验另行启动。

### 公开题与同一研究的恢复

`run_research_cases.py` 从 `tasks.json` 只取题目和材料文件名。在仓库外指定全新目录，禁止把评测答案或其他研究会话放进实验项目。每一题都有独立的 Board、角色、工作区和保存的提示。试验配置只在该目录生效，使用 Westlake DeepSeek Flash 及该试验专用的自动计划设置。模型的操作仍遵循当地执行权限。在允许模型使用项目工具的隔离环境中运行。真实调用要求显式传入 `--live` 并预先配置 `MISAKA_WESTLAKE_API_KEY`。

```powershell
python examples/context-engineering/run_research_cases.py --case 07 --materials $materials --out $trial --live
python examples/context-engineering/run_research_cases.py --case 07 --materials $materials --out $trial --live --resume
```

第二条只用于中断后继续。切换题号可用 01–09。最低工资固定结构组另加 `--initial-plan` 指向单独导出的第一版计划 JSON。升级组另开目录，用 `--case 09 --upgrade-case`。若出现真实分歧，查看当前问题、追加研究内容和预计消耗，在恢复命令中同时给出 `--request-id` 和 `--choice deep` 或 `--choice finish`。保留原始的待选择记录，普通恢复不会替用户选择。

`sources.json` 记录已纳入项目的来源和指纹。表 3 的州别栏转录件必须对应期刊第 780 页、PDF 第 9 页。不要按同名文件或文本分块序号推断原页。查看 `board-*.json` 对照研究编号、各任务代次和结算事件，查看 `verify-*` 区分保存时与当前质量，再逐项检查 `project/final` 的实际交付。

### 参数对照与解释

- 用 `run_summary_crossover.py --help` 查看摘要单变量实验。先固定输入和模型，只有一个条件变化时再讨论因果。单独统计超时、截断、缺失回执和实测推理量。
- `MISAKA_TRIAL_EFFORT=none` 仅供试验。它将配置的关闭档位映射到兼容 Chat Completions 的 `reasoning_effort=none`。检查 `wire_reasoning_none` 与服务商实际回报，先确认端点支持这个值。此设置不改变其他用户的配置。
- 报刊试验可设置 `MISAKA_TRIAL_SHORT_NOTES=1` 为 33 批增加一行写作和计数提示。逐条核对 `note_lengths` 和 `front_lengths`。若末稿因为长度中断，先检查保留的版本，再用原参数加 `--continue-final` 续写。核验 `all_checkpoint_ids` 和 `full_first_prompt_readback_ids`，未经过完整原文比对的工具调用不能证明原件回读成功。
- `LCM_RECOVERY_HEADROOM` 控制实际恢复后的预留，默认为 0.1。保留常规压缩阈值。`LCM_SUMMARY_TIMEOUT_MS` 是同次摘要决策的总时限。`LCM_SUMMARY_TARGET_TOKENS` 限定目标，`LCM_SUMMARY_OUTPUT_TOKENS` 包括推理和两级尝试，值 0 关闭额外决策上限。已预留的任务上限始终生效。
