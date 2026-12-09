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

## 黑白评测工作台

    python -m vlm_eval gui

从项目目录运行，默认在 127.0.0.1:8765 打开。首次进入会生成离线样例，可查看分数、点击时间戳定位证据、下载 Markdown 缺陷报告或比较样例版本。

1. **连接模型。** 「扫描这台电脑」读取已登录 Codex CLI 的账户目录，列出支持图像输入的模型，选中后可直接保存使用。这里也会显示运行中的 Ollama（11434）、LM Studio（1234）和常见本机兼容服务（8000），以及常用下载目录里的模型文件。只有文件时，请先启动对应的模型服务。云端或自定义端口仍可以填写 Base URL，再获取模型列表或手填模型 ID。
2. **准备视频。** 可直接选「本地生成章鱼样片」，用 Pillow 和 FFmpeg 渲染固定的卡通用例。自定义主题可在「万相 · 按用例生成视频」中填写主题让模型生成用例、加载内置用例或导入 JSON，勾选后由 Wan 2.6 生成 720p MP4。万相需要其独立 API Key，可在表单填写或通过 `DASHSCOPE_API_KEY` 环境变量提供。也可以继续上传命名为 `<case_id>.mp4` 的已有视频。
3. **逐项评分。** 「生成后自动评分」会在 MP4 保存后启动。章鱼样片用内置测量核对盖章顺序与音画时差，其余维度保留待复审。万相视频用所连裁判，评分前验证视觉输入。关闭自动评分可只生成视频。生成的成片可以在证据预览下载，即使裁判请求失败也保留。连接、用例、视频和结果默认写入 `runs/workspace`。裁判的 API Key 可选用 Windows 加密保存，万相表单的密钥仅供当前生成任务使用。
4. **查看缺陷。** 工作台按维度与受控标签聚合 1–2 分样本。一条用例可以进入多个组，报告分别给出用例数和标签命中数。处理失败与待复审单独显示。

本地渲染依赖 `python -m pip install Pillow` 和 PATH 上的 `ffmpeg`、`ffprobe`。万相使用异步任务，每条用例单独提交并保存任务 ID，完成后将成片保存为 `runs/workspace/<评测ID>/videos/<case_id>.mp4`。生成会按万相的服务规则计费。北京账号可用默认域名，其他区域请填写该 API Key 对应的服务域名。 [万相文生视频 API](https://help.aliyun.com/en/model-studio/legacy-wan-text-to-video-api-reference) · [ComfyUI 万相节点](https://github.com/Comfy-Org/ComfyUI/blob/master/comfy_api_nodes/nodes_wan.py)

### 在网页上调用 Codex 生成动画

在「新建评测 → 视频来源」选「Codex CLI · 本地生成动画」，勾选用例后点击「生成 MP4」或「生成 MP4 并评分」。工作台复用已登录的本机 Codex CLI，生成模型 ID 留空时读取账户目录。生成由 Codex 编写二维动画场景与时间线，工作台用 Pillow 和 FFmpeg 渲染图形及短提示音，适合有明确动作顺序的简洁 2D 用例。此入口使用本机 CLI，无需生成接口 URL 或生成 API Key。

「测试用例」里的「生成用例」调用已连接的模型出题，输出提示词与验收条件。成片由底部的生成按钮按所选视频来源创建。 [Codex 非交互模式](https://learn.chatgpt.com/docs/non-interactive-mode)

### 自动调用自己的视频模型

在「新建评测 → 视频来源」选「自己的模型 · 自动生成视频」。填写生成器的模型 ID、完整生成接口 URL 和可选 API Key，勾选用例后运行。工作台负责提交、轮询、下载、校验和落盘，勾选「生成后自动评分」会继续调用已连接的裁判。已生成的文件保留在评测记录中。

自定义入口使用下面的 HTTP 约定。已有推理服务可以暴露同样的入口，服务端收到 `prompt` 后用自己的模型出片。工作台向所填 URL 发送 JSON `POST`，可选密钥放在 `Authorization: Bearer …` 请求头。

```json
{"case_id":"moon-post-octopus","model":"my-video-model","prompt":"一段固定镜头的章鱼盖章视频"}
```

| 模式 | 生成服务返回 |
| --- | --- |
| 同步返回视频 | `200` 和 `Content-Type: video/mp4`，正文为 MP4 字节。 |
| 同步返回地址 | `200` JSON `{"video_url":"/files/clip.mp4"}`。 |
| 异步生成 | `202` 的 `Location` 请求头或 JSON `{"task_id":"x123","status_url":"/jobs/x123"}`。被查询时可返回 `{"status":"running"}`，完成后返回 `{"status":"succeeded","video_url":"/files/clip.mp4"}` 或直接返回 MP4。失败返回 `{"status":"failed"}`。 |

任务状态地址与生成接口同源。视频放在另一域名时，在表单明确填写「跨域下载来源」，下载请求不附带生成 API Key。本机环回接口可以用 HTTP，远程接口使用 HTTPS。生成的视频按 `case_id.mp4` 保存，适用工作台的 60 秒和 12 MiB 上限。 [HTTP 202 的任务查询方式](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Status/202)

| API 协议 | 发送内容 | 音画同步 |
| --- | --- | --- |
| Gemini 视频 | 原始 MP4 | 模型必须支持音视频输入 |
| OpenAI 兼容抽帧 | 带时间戳的顺序图片 | 有音轨时留待复审 |
| OpenAI 兼容视频 | Base64 MP4 的 video_url | 模型明确支持音频理解时可启用 |
| Codex CLI | 复用 CLI 登录，通过 Codex 服务评测带时间戳的截图 | 有音轨时留待复审 |

模型发现只说明本机服务报告了该模型，是否能看图由视觉验证检查。视觉验证只检查基础输入能力，六维质量和音画判断仍需对照实际素材验收。FFprobe 能独立识别要求声音却没有音轨的情况。当前的 badcase 聚合基于受控标签。

检测到 `dsh` 时，扫描面板会显示 DeepSeek Harness 的安装状态。只有本机 3080 端口的 `/v1/models` 返回模型清单，才会把这些模型列为可选端点。DSH 登录属于当前 Harness 应用。独立使用 DeepSeek 抽帧裁判，可以通过面板预填官方端点 `https://api.deepseek.com` 和模型 `deepseek-flash`，再填写 API Key，执行视觉验证。 [DSH 模型配置](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/user/guide/providers.md) · [DeepSeek 图像输入](https://api-docs.deepseek.com/guides/vision/)
[Codex App Server](https://learn.chatgpt.com/docs/app-server) · [Ollama 模型列表](https://docs.ollama.com/api/tags) · [LM Studio 兼容模型列表](https://lmstudio.ai/docs/developer/openai-compat/models) · [OpenAI 视觉输入](https://platform.openai.com/docs/guides/images-vision) · [阿里云视频输入](https://www.alibabacloud.com/help/en/model-studio/vision)

## 评测自己的视频

先生成用例，把每条 prompt 交给待测生成器，再按 case_id 保存 MP4。JSON 用例中的 focus 和 check 用于指定专项判据。候选与基线共用一份用例。使用设有 GEMINI_API_KEY 或 GOOGLE_API_KEY 的终端，替换 MODEL_ID 为账户可用且支持视频及结构化 JSON 的 Gemini 模型。

    python -m vlm_eval.cases cases.json
    python -m vlm_eval evaluate cases.json ./videos-v1 baseline.json --model MODEL_ID --generator v1
    python -m vlm_eval evaluate cases.json ./videos-v2 candidate.json --model MODEL_ID --generator v2
    python -m vlm_eval report candidate.json badcases.md
    python -m vlm_eval compare baseline.json candidate.json regression.md --fail-on-regression

其他 API 可以通过 --provider chat-frames 或 --provider chat-video 切换，配合 --base-url、--model、--api-key-env 指定模型和凭据。兼容视频模式可用 --audio 启用音画评测。默认仍为 Gemini。

评测会把所选协议需要的媒体和用例文字发送给对应端点。单条视频上限为 60 秒和 12 MiB，抽帧模式首轮最多 12 张、复核最多 24 张。该流程保留原始评分、判据、时间戳、裁判版本、视频 SHA-256 和失败原因。部分视频处理失败时仍写出结果，命令返回 2。compare 在检测到指定分差的回归时返回 3，适合用于迭代检查。
[Gemini 视频输入](https://ai.google.dev/gemini-api/docs/video-understanding) · [结构化输出](https://ai.google.dev/gemini-api/docs/structured-output) · [FFprobe](https://ffmpeg.org/ffprobe.html)

### 逐项问答、复核与人评

「新建评测」默认开启「逐项问答与三轮核验」，适用于上传和万相自动评分。命令行用 `--questions` 开启。「分歧复核」可选择另一条已保存的视觉连接，「指令遵循的文本判定」可选择文本模型。命令行 `--review-model`、`--text-model` 使用与首判相同的接口，GUI 可跨接口搭配。勾选「所有判据都跑三轮」或传入 `--all-votes`，首判通过项也会独立复查两次。

- **取证。** 抽帧接口以 24 fps 扫描低分辨率灰度图的局部和整体变化，从均匀帧与突变邻域选取首轮最多 12 张、复核最多 24 张。原生视频接口保留 MP4，以 2 fps 和 4 fps 请求服务采样。抽帧接口无法核对音频。
- **问答。** 优先采用用例指定的判据，缺失处补通用问题。裁判只给 `yes`、`no` 或 `unknown` 及时间证据，程序按权重与关键项规则汇总。疑似缺陷和不确定问题追加两次判断。三轮都答 `no`、标签一致且时间接近才确认缺陷。一票 `no` 或冲突留待复核。第三轮在前两次有分歧或证据不足时可升级到另一模型。原始票、实际模型与帧时间都记录在报告里。
- **指令遵循。** 可先由 VLM 按时间描述画面，再让文本模型根据这些观察对照原始指令。文本判定引用已有观察，遇到描述未覆盖的事件可留待确认，并进入视觉复核。
- **人评核对。** 在证据预览逐条标注判据，下载缺陷报告可以看到一致、漏判、错判与机器未明确判定的数量。原有盲评 CSV 仍可用于按维度拟合偏差并验证留出集。

常规评分继续提供 4 fps 首轮和可关闭的 8 fps 单次复核。回归对比须使用相同用例、裁判及复核配置。 [FFmpeg 滤镜](https://ffmpeg.org/ffmpeg-filters.html) · [VQAScore](https://github.com/linzhiqiu/t2v_metrics) · [时间顺序测试](https://github.com/llyx97/TempCompass)

## 人评对齐

工作台的证据预览支持「人工判定与评分」。整条视频可标通过、部分通过、不通过或待确认，也可单独填写六维的 1–5 分、逐项判据、证据时间点和修正备注。保存的标注与视频哈希及原始用例绑定。同一条成片可以从「换模型复判这条视频」选择已保存的视觉裁判，生成一份带来源的独立记录，并查看相同的人工标注。

批量校准仍使用命令行导出的盲评 CSV，网页标注单独保存在 `runs/workspace/human-reviews`。

    python -m vlm_eval export-labels candidate.json human-labels.csv
    python -m vlm_eval calibrate candidate.json human-labels.csv calibration.json

评审员按同一套判据填写 human_score，并按用例将 split 设为 fit 或 holdout。同一个用例的各维度都属于同一组。导出的标注表包含视频哈希，无裁判分数，便于盲评。校准对每个至少有 3 条拟合记录的维度估计平均偏差，将校准分裁剪到 1–5。报告在留出集上计算校准前后的 MAE 和 Spearman，只有配对样本充足且分数有变化时才报告相关系数。校准结果保存在独立 JSON 中供比较。本地演示未收集真人标签。

需要横向比较多个生成模型时，使用[独立 Benchmark 盲评站](benchmark/README.md)。它支持同题成对盲评、单条评分、ELO 排行榜和 CSV 导出。盲评站在本机 8787 端口运行，评审记录存入独立的 SQLite 数据库。

## 原创挑战用例「月球邮局的章鱼」

用例要求一只八条触手、戴金黄色围巾的小章鱼，用左触手先盖紫色月牙，再用右触手盖金色星星。画面包含两条持章触手、六条卷曲触手、持续保留的印记和两次提示音。用同一份用例和专项判据盲评三条 6.5 秒短片。星云背景、鲜明撞色和贴纸式轮廓将场景定位为梦幻的游戏卡通风。 [《乱涂！彩世界》官方展示](https://www.taptap.cn/app/748842)

| 版本 | 控制变量 | 独立测量 |
| --- | --- | --- |
| 正片 | 左月牙先盖、右星星后盖，提示音同步 | 月牙 2.00s，星星 4.50s，偏差 0ms |
| 顺序颠倒 | 只交换两次盖章顺序。最终画面、音轨保持相同 | 月牙 4.50s，星星 2.00s，偏差 0ms |
| 音效滞后 | 视频流逐字节相同，只把两个提示音各推迟 450ms | 月牙 2.00s，星星 4.50s，偏差 450ms |

专项表有 12 项判据，覆盖指令、主体、运动、因果与接触、构图与可辨识度、音画同步。每条判据独立输出通过、部分通过、失败或待复审，记录观测时间和缺陷标签。程序按权重汇总到 1–5 分，关键项失败将该维封顶 2 分。任一判据缺证时保留已判项和加权覆盖，暂停给出该维总分。只有抽帧输入的裁判无法核对声音，音画项会待复审。报告和工作台都可查看逐条记录。

工作台「新建评测」可选通用、卡通风或写实风。分类会保存到用例和报告，也会改变裁判的画风提示。选择卡通风即可加载这条章鱼挑战的内置用例。

生成样片需要 Pillow 和 FFmpeg。评测和工作台本身不依赖 Pillow。默认输出到 runs/workspace/challenge-cartoon，可在工作台的「评测记录」中查看。重复生成时请指定新的目录参数。

    python -m pip install Pillow
    python -m vlm_eval challenge
    python -m vlm_eval evaluate runs/workspace/challenge-cartoon/cases.json runs/workspace/challenge-cartoon/baseline runs/moon-post-vlm.json --provider codex-cli --model MODEL_ID --generator moon-post-baseline

像素和音轨测量只给这套可控素材的印记与同步项提供独立证据。其他维度留给模型或人评。参考 TempCompass 的事件重排和 VideoArgus 的固定判据、加权和关键项限分；本仓库的场景、美术、音源和代码为独立实现。 [TempCompass 源码](https://github.com/llyx97/TempCompass/blob/main/utils/process_videos.py) · [VideoArgus 源码](https://github.com/zzzmyyzeng/VideoArgus/blob/main/evaluate.py)
