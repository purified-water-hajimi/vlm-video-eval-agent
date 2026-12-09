# 视频生成 Benchmark

用同一套提示词对比多个视频生成模型。流程为准备视频、离线机器打分、盲测、生成排行榜与人机对齐报告。命令从包含 `benchmark/` 的目录运行。单独复制该目录也可以使用。

## 安装

- CLI 和报告需要 Python 3.10+（SQLite 3.35+）以及 PATH 上的 `ffmpeg`、`ffprobe`。Python 端只用标准库。
- 本地网站额外需要 FastAPI、Uvicorn。

```powershell
python -m pip install -r benchmark/human_eval/requirements.txt
```

截至 2026-12-09，离线抽帧参考 FFmpeg 的 `fps` 与 `scale`，指标维度参考 VBench。人评采用 Chatbot Arena 论文中的随机盲配思路，并使用固定 K 值在线更新 ELO。视频通过 Starlette `FileResponse` 提供字节范围请求。 [FFmpeg 滤镜](https://ffmpeg.org/ffmpeg-filters.html) · [VBench](https://github.com/Vchitect/VBench) · [Chatbot Arena 论文](https://arxiv.org/abs/2306.05685) · [Starlette FileResponse](https://starlette.dev/responses/#fileresponse)

## 从两个样片跑起

以下命令生成两条四秒色块测试片用于验证流程。正式评测时，让不同生成模型回答 `prompts.json` 中的同一题，并替换视频路径及模型名即可。建议使用浏览器可播放的 H.264 MP4，视频原文件须留在导入位置。

```powershell
New-Item -ItemType Directory -Force benchmark/runs/demo
ffmpeg -n -f lavfi -i 'color=c=red:s=320x180:r=24:d=2' -f lavfi -i 'color=c=blue:s=320x180:r=24:d=2' -filter_complex '[0:v][1:v]concat=n=2:v=1:a=0' -c:v libx264 -pix_fmt yuv420p benchmark/runs/demo/a.mp4
ffmpeg -n -f lavfi -i 'color=c=blue:s=320x180:r=24:d=2' -f lavfi -i 'color=c=red:s=320x180:r=24:d=2' -filter_complex '[0:v][1:v]concat=n=2:v=1:a=0' -c:v libx264 -pix_fmt yuv420p benchmark/runs/demo/b.mp4
python -m benchmark.score --video benchmark/runs/demo/a.mp4 --prompt-id 61 --dims all --model Demo-A --db benchmark/runs/demo/demo.sqlite3
python -m benchmark.score --video benchmark/runs/demo/b.mp4 --prompt-id 61 --dims all --model Demo-B --db benchmark/runs/demo/demo.sqlite3
python -m benchmark.human_eval --db benchmark/runs/demo/demo.sqlite3
```

访问 `http://127.0.0.1:8787`，填评审员代号后可投 A、B、平局或跳过。也可切换到单条 1–5 分，按题目重点维度评分。刷新页面或用同一代号返回会继续上次未提交的任务。后台访问码由服务启动时打印，也可用 `BENCHMARK_ADMIN_KEY` 固定。后台展示总榜、分维度榜、单条分数分布、人机散点，并可导出评语 CSV。

```powershell
python -m benchmark.report --db benchmark/runs/demo/demo.sqlite3 --output benchmark/runs/demo/report.md
```

默认 SQLite 和报告位置分别为 `benchmark/runs/benchmark.sqlite3`、`benchmark/runs/report.md`。报告重复生成时用 `--output` 指向新文件。SQLite 保存 `runs`、`videos`、`scores`、评审和 ELO 数据。视频通过路径和内容哈希登记，移动原件后可用同样参数重新导入。导入前请清除样片中会揭示模型身份的水印、片头或媒体元数据，并确保两边使用同样的处理流程。

### 保留集

从仓库外的未公开 JSON 题集导入视频，题目设 `"public": false`，使用 `--prompts` 指向该 JSON，并给 `--db` 单独的本地路径。用以下命令启动保留集盲评与生成报告。

```powershell
python -m benchmark.human_eval --db D:/private/eval.sqlite3 --split private --port 8788
python -m benchmark.report --db D:/private/eval.sqlite3 --split private --output D:/private/report.md
```

启动前在当前进程环境分别设置 `BENCHMARK_PRIVATE_KEY`（评审登录）与 `BENCHMARK_ADMIN_KEY`（后台、CSV）。公开站和报告默认使用 `public`，即使误用混合 DB 也只查询公开协议。旧版题集哈希覆盖全题库，重新打分会创建按 split 指纹的新协议，旧票继续留在旧协议中。

评审代号绑定浏览器会话 30 天，刷新可续评。代号已在另一会话使用时，页面会提示使用原有会话或输入其他代号。取题和评审登录按来源限流，投票另按来源及评审代号限流。维度榜需要后台访问码，可按评测口径和维度分页。后台散点图可按维度和人评模式筛选。

### 输出裁判判据

从运行配置模板复制一份配置，将 `scoring_model.name` 设为 Gemini 请求模型 ID，`scoring_model.version` 设为返回的 `modelVersion`，将 `scoring_prompt_version` 设为 `benchmark-gemini-checklist-v1`。两条命令应使用同一份题库、视频和配置。

```powershell
python -m benchmark.judge_export --video clip.mp4 --prompt-id 81 --config local-config.json --response-json gemini-response.json --output judge.json
python -m benchmark.score --video clip.mp4 --prompt-id 81 --config local-config.json --judge-json judge.json
```

`--response-json` 重放原始 Gemini 响应。在线调用改传 `--online`，并在本机环境设置 `GEMINI_API_KEY`。提交视频前需允许素材外发。裁判桥沿用 `vlm_eval` 的 MP4 输入上限 60 秒、12 MiB，Benchmark 像素打分可处理 120 秒。证据不充分时保留 `null`，由人工复审。

### 外部客观指标

`--metrics-json` 接受本地 runner 的摘要，顶层为 `format_version: 1`、`video_sha256` 和 `metrics`。每个指标条目包含 `model`、`version`、权重文件的 `weights_sha256`、可复现的 `sampling` 描述和 `values`。元数据进入评分口径；结果和源视频哈希校验通过以后才会替换对应的像素代理值。

| 键 | runner 负责计算的 `values` |
| --- | --- |
| `dino` | `mean_cosine`、`min_cosine` 为首帧与其他帧的表征余弦相似度，范围 −1 到 1 |
| `raft` | `mean_motion`、`mean_jitter` 为固定时间步长下帧间光流幅值及其变化，按画面对角线归一至 0–1 |
| `aesthetic` | `mean_score` 为明确标定到 0–1 后的逐帧美学均值 |

本仓库验证三种数据契约和得分转换，推理与权重由本地 runner 提供。日志写入项目根的 `runs/bench.log`，评分结果 JSON 仍从标准输出读取。

60 秒以上的样片沿用连续的抽帧时间轴，FFmpeg 解码最多使用 8 个线程。环境已有 NumPy 时，灰度、帧差和颜色覆盖按固定帧数分批计算，缺少 NumPy 时使用原来的 Python 计算。报告小字区分别显示解码和评分耗时。

在仓库根目录运行 `python bench_checklist.py` 可验证八条验收项。脚本用临时样片、模拟裁判响应和临时数据库跑离线检查，盲评项依赖 FastAPI 的 TestClient 和 httpx。每条会列出通过或不通过及依据，有失败时退出码为 1。

## 用主站结果做真人对齐实验

使用相同用例、评分规则和裁判设置，保存每个生成模型的逐项问答结果。一个模型在同一题上只放一条成片。

```powershell
python -m vlm_eval alignment prepare runs/alignment runs/model-a/result.json runs/model-b/result.json
python -m benchmark.human_eval --db runs/alignment/human.sqlite3
python -m vlm_eval alignment report runs/alignment runs/alignment/report.json
```

`prepare` 复制已核对哈希的成片，生成独立盲评库，按提示词分配拟合和留出集。多个模型对同一题的成片始终在同一侧，重复视频也不会跨集。每条视频按用例的重点维度评分。每位真人评审员用自己的代号进入「单条 1–5 分」，按界面上的同一套判据独立打分。成对投票仍可用于偏好榜。

`report` 只用单条人评作 1–5 分真值。默认每个样本至少两位评审员，报告真人互评误差和有效覆盖，并在同一批留出样本上比较首判与复核的 MAE 和 Spearman。只在每个裁判、维度有不少于三个独立拟合题组时估计分数偏差。成对偏好是相对比较，单独查看。报告状态为 `awaiting_reviews` 表示留出集还缺真人评分，`insufficient_pairs` 表示有真人评分但机器首判和复核缺少可成对的分数。

## 题库与配置

- 120 道题按六个维度各 20 道。每维 16 道公开，4 道用于演练保留集流程。仓库中的题对可见仓库的人均可见。正式保留题另存于未公开位置，设 `public: false`，通过 `--prompts` 传入，并保管独立的 DB、导出和成片。
- 使用 `--config` 给不同批次传入各自的 JSON。模板登记 few-shot、pass@k、thinking、工具权限、裁判模型与评分提示词版本、题库版本、来源、生成耗时和 token。`dataset.split` 为 `auto` 时逐题读取 `public`，也可限定为 `public` 或 `private`。实际配置、题集哈希、抽样口径与 FFmpeg 版本落库。`harness` 可填写 agent 脚手架与版本，模型身份通过 `--model` 指定。
- `elapsed_seconds` 和 `tokens` 是当前提交样片的生成成本，支持 `null`。评分耗时由 CLI 额外实测。CLI 评定输入的成片。`pass_at_k` 与 `samples` 登记上游采样及选片口径，选片由上游完成。MVP 的盲评每题、每模型、每口径只取最早登记且可播放的一条。正式复跑应使用对应新数据库或新版本名。
- 同口径且同题的视频才会盲配。每个评审员代号与题目模型对只允许提交一次，单条模式同理。每 10 分钟每代号 30 次、每 IP 120 次，包含跳过。ELO 从 1500 起算，K=32，整体榜与各维榜独立更新。本地代号用于续评和去重，适用于可信评审员。报告按口径独立统计，标出参数、覆盖和方法差异。

## 三层评判

| 层级 | 实现 |
| --- | --- |
| 程序化 | 验证文件并抽取 96×54、8 fps 画面，最长 120 秒。主体使用首帧灰度平均差的均值和最差值，运动使用连续帧差的变化幅度与活动门槛，美学使用亮度与边缘强度。第 61 题固定时间窗中测量红、蓝和绿色像素面积，按双清单算分。视频解码失败记 0 并返回退出码 2。 |
| VLM 裁判 | 文本、多物体、多视角的其余专项可用 `--judge-json` 导入外部裁判判据。程序严格校验格式、来源绑定和证据时间，失败记 0 并返回退出码 2。缺少裁判结果或证据标为 `needs_review`，分数为 `null`。 |
| 人评 | 无标准答案的审美偏好以及主体、语义等需要复核的样本可进入盲评。机器和人评分别保存，后台与报告显示分歧。 |

客观代理回报 0–1。运动门槛会压低静止样片的运动分，合法的相机运动、场景切换或照明变化也可能影响主体和运动代理值。亮度和边缘强度只能反映画面的部分技术特征。`--dims` 接受 `all` 或逗号分隔的维度 ID。`all` 下，语义题的双清单只适用于该题重点维度。

裁判 JSON 顶层字段为 `prompt_id`、`video_sha256`、`dimension`、`scoring_model`、`scoring_prompt_version`、`checkpoints`。前三项绑定当前题、成片、专项维度；裁判名称、版本和评分提示词版本须与实际 `--config` 相同。`checkpoints` 仍有 `must_include`、`must_avoid` 两表，逐项复制原判据，保持顺序。以下是 `must_avoid` 表中的一条示例。

```json
{"check":"两者左右互换","observed":false,"time_s":1.25,"note":"红勺一直位于杯子右侧"}
```

`observed` 表示判据写的现象是否出现。必须出现项预期 `true`，必须避免项预期 `false`。已判项须给出秒数与说明。证据不足的项将 `observed` 和 `time_s` 写为 `null` 并说明原因，整维进入复审队列。先运行 CLI 可取得成片 SHA-256。提供实际裁判版本时应提前用同一份配置导入同批两侧。MVP 自身只运行离线代理与结构化校验，直接调用裁判和 DINOv2、光流、美学权重留给后续适配。

报告整体及分维度统计 Spearman，成对偏好使用每个视频的平均得分（胜 1、平 0.5、负 0），单条评分线性映射到同一区间。两种人评模式分别计算，样本少于三条或任一列恒定时显示空值。报告还列出待复审用例、最大分歧、成本覆盖与训练污染风险。
