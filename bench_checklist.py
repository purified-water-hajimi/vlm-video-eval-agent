"""Check all eight acceptance criteria with temporary, offline samples."""

from argparse import Namespace
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmark.activity import configure_logging
from benchmark.common import CHECKS, DIMENSIONS, ROOT, dump, load_json, load_prompts, read_database
from benchmark.judge_export import VERSION, export
from benchmark.report import DIMENSION_FAMILIES, markdown, report_data, spearman
from benchmark.score import SEMANTIC, dimensions, ffmpeg_call, score

NAMES = ("题量与分组", "三级判分", "双清单", "参数与成本披露", "盲评、ELO 与 Spearman",
         "Agent harness 标注", "公开集与保留集", "未对齐显式告警")


def require(condition, evidence):
    if not condition:
        raise ValueError(evidence)


def save(root, name, value):
    path = root / name
    path.write_text(dump(value), encoding="utf-8")
    return path


def sample_runs(root, prompts):
    video = root / "control.mp4"
    ffmpeg_call("ffmpeg", ["-v", "error", "-n", "-f", "lavfi", "-i", "color=red:s=96x54:r=8:d=2",
                           "-f", "lavfi", "-i", "color=blue:s=96x54:r=8:d=2", "-filter_complex",
                           "[0:v][1:v]concat=n=2:v=1:a=0", "-c:v", "mpeg4", str(video)])
    template = load_json(ROOT / "run_config.json")
    template.update(harness="smoke-agent/v1", elapsed_seconds=1.5, tokens={"input": 12, "output": 3, "thinking": 0})
    base = save(root, "public.json", template)
    divergent = save(root, "divergent.json", {**template, "tool_permissions": ["fixture"]})
    db = root / "bench.sqlite3"

    def register(prompt_id, model, config, judge=None):
        return score(Namespace(video=video, prompt_id=prompt_id, model=model, dims=dimensions("all"), db=db,
                               config=config, prompts=ROOT / "prompts.json", judge_json=judge))

    control = register("61", "Smoke-A", base)
    register("61", "Smoke-B", base)
    register("61", "Smoke-Other", divergent)
    prompt = next(item for item in prompts.values() if not item["public"] and item["dimension"] in SEMANTIC)
    model = {"name": "fixture-gemini", "version": "fixture-v1"}
    private_config = save(root, "private.json", {**template, "scoring_model": model, "scoring_prompt_version": VERSION})
    answers = {f"{key}_{i}": {"observed": key == "must_include", "evidence": [
        {"start_s": 1, "end_s": 1, "observation": "fixture"}]}
        for key in CHECKS for i, _ in enumerate(prompt["checkpoints"][key], 1)}
    response = save(root, "response.json", {"modelVersion": model["version"], "candidates": [
        {"finishReason": "STOP", "content": {"parts": [{"text": dump(answers)}]}}]})
    output = root / "judge.json"
    export(Namespace(video=video, prompt_id=prompt["id"], prompts=ROOT / "prompts.json",
                     config=private_config, response_json=response, output=output))
    private = register(prompt["id"], "Smoke-Private", private_config, output)
    return db, control, private, prompt["dimension"]


def get_report(path, split="public"):
    with read_database(path) as db:
        return report_data(db, split)


def blind_review(path):
    from fastapi.testclient import TestClient

    from benchmark.human_eval.app import create_app

    headers = {"X-Benchmark-Workspace": "1"}
    with TestClient(create_app(path, "fixture-admin"), base_url="http://localhost") as client:
        client.post("/api/session", headers=headers, json={"reviewer": "smoke"}).raise_for_status()
        pair = client.post("/api/next/pair", headers=headers).raise_for_status().json()
        require(pair["assignment"] and "Smoke-" not in dump(pair), "成对任务为空或暴露模型名")
        client.post("/api/review/" + pair["assignment"], headers=headers,
                    json={"outcome": "a"}).raise_for_status()
        single = client.post("/api/next/single", headers=headers).raise_for_status().json()
        client.post("/api/review/" + single["assignment"], headers=headers,
                    json={"outcome": "score", "score": 4}).raise_for_status()
    voted = next(group for group in get_report(path)["groups"] if group["reviews"]["pair"])
    ratings = sorted(row["elo"] for row in voted["elo"] if row["dimension"] == "overall")
    require(ratings == [1484, 1516], "ELO 未按成对票更新")
    require(voted["reviews"]["single"] == 1 and any(
        point["mode"] == "single" and point["human"] == .75 for point in voted["points"]), "单条评分未配对")
    pairs = [{"machine": x, "human": y} for x, y in [(1, 3), (1, 3), (5, 1)]]
    require(spearman(pairs) == -1, "Spearman 并列秩有误")
    return "会话盲评、整体 ELO 1484/1516、单条 4 分映射 0.75、并列秩 ρ=-1"


def main():
    configure_logging()
    outcomes = {}

    def check(number, verify):
        try:
            detail = verify()
        except Exception as exc:
            outcomes[number] = False, str(exc)
        else:
            outcomes[number] = True, detail

    def counts():
        sizes = Counter(item["dimension"] for item in prompts.values())
        require(set(sizes) == set(DIMENSIONS) and min(sizes.values()) >= 20, "缺维度或有维度少于 20 题")
        require(set(DIMENSION_FAMILIES.values()) == {"文本", "运动", "多模态"}, "题型分组缺失")
        return f"{len(prompts)} 题，各维至少 {min(sizes.values())} 题"

    def checklist():
        require(all(set(item["checkpoints"]) == set(CHECKS) and all(item["checkpoints"].values())
                    for item in prompts.values()), "存在清单缺失或为空的题")
        return "全部题目包含非空 must_include 和 must_avoid"

    with TemporaryDirectory(prefix="benchmark-check-") as folder:
        try:
            prompts = load_prompts(ROOT / "prompts.json")
        except (ValueError, OSError) as exc:
            outcomes.update({i: (False, str(exc)) for i in range(1, len(NAMES) + 1)})
        else:
            check(1, counts)
            check(3, checklist)
            try:
                db, control, private, private_dimension = sample_runs(Path(folder), prompts)
                public_report = get_report(db)
                public_md = markdown(public_report)
                private_md = markdown(get_report(db, "private"))
            except Exception as exc:
                outcomes.update({i: (False, f"评分或报告准备失败 · {type(exc).__name__} · {exc}")
                                 for i in (2, 4, 5, 6, 7, 8)})
            else:

                def scoring():
                    color = control["scores"]["text_alignment"]
                    judge = private["scores"][private_dimension]
                    require(color["method"] == "color_sequence_v1" and color["score"] == 1,
                            "红蓝对照未通过程序化清单")
                    require(judge["method"] == "vlm_checklist_v1" and judge["score"] == 1,
                            "重放的裁判判据未通过验证")
                    require(control["scores"]["multiview_consistency"]["status"] == "needs_review",
                            "无判据的语义专项没有保留待复审状态")
                    return "颜色规则 1.0、VLM 重放 1.0、开放项待人工复审"

                def disclosure():
                    fields = ("few_shot.count", "pass_at_k.k", "thinking.max_tokens", "tool_permissions",
                              "scoring_model.version", "scoring_prompt_version", "prompt_version",
                              "dataset.source", "elapsed_seconds", "token.input", "文本题数", "独立题数")
                    require(all(field in public_md for field in fields), "报告小字区存在缺项")
                    group = next(group for group in public_report["groups"] if len(group["models"]) == 2)
                    costs = group["models"][0]["costs"]
                    require(costs["elapsed_seconds"]["total"] == 1.5 and costs["token.input"]["total"] == 12,
                            "小字区未读取落库实际成本")
                    return "口径快照、题型覆盖、生成耗时 1.5 秒、输入 token 12"

                def harness():
                    require("smoke-agent/v1" in public_md and control["config"]["harness"] == "smoke-agent/v1",
                            "harness 未进入协议或小字区")
                    return "Agent harness 已落库并披露"

                def isolation():
                    require("Smoke-Private" not in public_md and "Smoke-Private" in private_md
                            and "Smoke-A" not in private_md and "训练污染风险" in public_md,
                            "保留集、公开集或训练污染披露有误")
                    return "公开与保留报告互相隔离，含训练污染说明"

                def alignment():
                    tools = next(row for row in public_report["alignment"] if row["field"] == "tool_permissions")
                    require(tools["status"] == "未对齐" and "参数未对齐" in public_md, "工具权限不同但未告警")
                    return "同题不同工具权限产生独立口径并显式告警"

                for number, verify in ((2, scoring), (4, disclosure), (5, lambda: blind_review(db)),
                                       (6, harness), (7, isolation), (8, alignment)):
                    check(number, verify)

    for number, label in enumerate(NAMES, 1):
        passed, detail = outcomes[number]
        status = "通过" if passed else "不通过"
        print(f"{number}. {status} · {label} · {detail}")
    return 0 if all(passed for passed, _ in outcomes.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
