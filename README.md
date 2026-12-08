# VLM 视频评测 Agent

面向视频生成的质量评测工具。先生成带验收条件的用例，再根据原始提示词、视频和音轨给出六维分数及时间戳证据。报告用于定位复审样本并比较同一用例在两个版本上的变化。

## 选型

截至 2026-12-08，GitHub 页面显示以下 Star 数。

| 仓库 | Star | 取舍 |
| --- | ---: | --- |
| [video-qc-bench](https://github.com/kaigani/video-qc-bench) | 0 | 主参考。它用专门判据检查连续性和物理缺陷。仓库未见许可证，因此仅参考方法，本项目代码、用例及素材独立实现。 |
| [VideoArgus](https://github.com/zzzmyyzeng/VideoArgus) | 9 | 参考按用例编写可观察的判据。只参考设计，避免依赖研究环境及模型权重。 |
| [Video-Bench](https://github.com/Video-Bench/Video-Bench) | 82 | Apache-2.0，参考维度划分和人评对齐。直接改造能沿用基准资源，独立实现更容易控制本地依赖、用例口径和回归数据格式。 |

VLM 容易依靠静态画面猜测时间顺序。运动与物理判据应引用多个时刻，音画同步应先确定存在可对齐的事件。 [TempCompass](https://aclanthology.org/2024.findings-acl.517/)

## 第一阶段，用例和评分规则

运行 `python -m vlm_eval.cases cases.json` 可生成 12 个固定用例，六个维度各有两条重点用例。每条用例带有稳定 ID、生成提示及可复核的专项判据。视频文件使用 `<case_id>.mp4` 命名。

六维包括指令遵循、主体一致、运动质量、物理合理性、画面美学、音画同步。各维度统一使用 1–5 分，1 表示明显失败，3 表示局部瑕疵，5 表示证据支持通过。缺少证据时进入待复审；没有适用事件时标为不适用。

## 运行离线演示

需要 Python 3.10+ 和 PATH 上的 FFmpeg/FFprobe。核心程序只用 Python 标准库。

    python -m vlm_eval demo runs/showcase
    python -m unittest discover -s tests -v

演示会生成 6 条用例的基线版和候选版，共 12 个 MP4，直接从画面亮度和音频振幅测量闪光与提示音的起点。
在候选版中引入两处变化。pulse-01 的提示音滞后 450 ms。pulse-04 移除音轨。两项均从 5 分降为 1 分。
查看 runs/showcase/candidate.md 的缺陷分组，以及 runs/showcase/regression.md 的逐项回归。
离线演示只验证这类受控音画同步事件及报告流程。其余维度标为待复审。

## 评测自己的视频

先生成用例，把每条 prompt 交给待测生成器，再按 case_id 保存 MP4。JSON 用例中的 focus 和 check 用于指定专项判据。候选与基线共用一份用例。使用设有 GEMINI_API_KEY 或 GOOGLE_API_KEY 的终端，替换 MODEL_ID 为账户可用且支持视频及结构化 JSON 的 Gemini 模型。

    python -m vlm_eval.cases cases.json
    python -m vlm_eval evaluate cases.json ./videos-v1 baseline.json --model MODEL_ID --generator v1
    python -m vlm_eval evaluate cases.json ./videos-v2 candidate.json --model MODEL_ID --generator v2
    python -m vlm_eval report candidate.json badcases.md
    python -m vlm_eval compare baseline.json candidate.json regression.md --fail-on-regression

评测会把对应的输入 MP4 和用例文字发送给 Gemini。单条视频上限为 60 秒和 12 MiB，请在使用隐私或受限素材前确认有上传授权。该流程保留原始评分、判据、时间戳、裁判版本、视频 SHA-256 和失败原因。部分视频处理失败时仍写出结果，命令返回 2。compare 在检测到指定分差的回归时返回 3，适合用于迭代检查。
[Gemini 视频输入](https://ai.google.dev/gemini-api/docs/video-understanding) · [结构化输出](https://ai.google.dev/gemini-api/docs/structured-output) · [FFprobe](https://ffmpeg.org/ffprobe.html)

首轮以 4 fps 抽样。指令、主体、运动、物理、音画等维度如果仍待复审，Agent 只为这些维度追加一轮 8 fps 复核。
结果保存复核维度、成功补齐的维度以及复核失败原因。只有实际模型版本一致才将复核分数写回该用例。
可用 --no-recheck 跳过复核。两次回归比较须用同一复核设置。

## 人评对齐

    python -m vlm_eval export-labels candidate.json human-labels.csv
    python -m vlm_eval calibrate candidate.json human-labels.csv calibration.json

评审员按同一套判据填写 human_score，并按用例将 split 设为 fit 或 holdout。同一个用例的各维度都属于同一组。导出的标注表包含视频哈希，无裁判分数，便于盲评。校准对每个至少有 3 条拟合记录的维度估计平均偏差，将校准分裁剪到 1–5。报告在留出集上计算校准前后的 MAE 和 Spearman，只有配对样本充足且分数有变化时才报告相关系数。校准结果保存在独立 JSON 中供比较。本地演示未收集真人标签。
