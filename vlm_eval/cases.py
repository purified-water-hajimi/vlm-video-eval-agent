"""Stable, versioned prompts and scoring criteria."""

import argparse
import json
import re
from pathlib import Path

RUBRIC_VERSION = "1"
CHECKLIST_VERSION = "2"
CATEGORIES = {
    "general": ("通用", "依照提示词明确要求的画风评测。"),
    "cartoon": ("卡通风", "以卡通表现评估造型、配色与构图。允许有意的夸张和弹性，"
                "同时检查角色结构、关键动作、接触与事件顺序。"),
    "realistic": ("写实风", "按写实表现检查光照、材质、动作和可见接触是否一致。"),
}
RUBRIC = {
    "instruction": ("指令遵循", "主体、属性、动作及先后顺序是否满足提示词",
                    ("missing_requirement", "wrong_attribute", "wrong_order")),
    "identity": ("主体一致", "同一主体的外观、数量和关键特征是否随时间保持一致",
                 ("identity_drift", "object_pop")),
    "motion": ("运动质量", "观察相邻时刻的连续性，区分主体运动、镜头运动和有意停顿",
               ("freeze", "jitter", "jump")),
    "physics": ("物理合理性", "可见接触、遮挡、受力和轨迹是否符合场景设定",
                ("clipping", "implausible_trajectory", "missing_contact")),
    "aesthetics": ("画面美学", "按提示风格检查构图、曝光和画面伪影",
                   ("composition", "exposure", "visual_artifact")),
    "av_sync": ("音画同步", "观察可定位的声音事件与画面事件是否对齐",
                ("delayed_audio", "early_audio", "missing_audio")),
}

# Every generated case has a focus check in addition to the shared six dimensions.
TEMPLATES = {
    "instruction": (
        ("固定镜头拍摄桌上的{item}。先由一只手打开它，再把一张白纸放在左边。",
         "逐一检查打开和放白纸两个动作，核对先后顺序与左右位置。", ("木盒", "纸盒")),
    ),
    "identity": (
        ("一个带{item}的背包从左向右滑过，短暂被柱子挡住后重新出现。固定镜头。",
         "比较遮挡前后的背包数量、颜色和标记。", ("红色圆标", "黄色三角标")),
    ),
    "motion": (
        ("固定镜头拍摄{item}沿直线匀速经过桌面，完整保留从左到右的过程。",
         "检查主体轨迹的方向、停顿、抖动和位置跳变。", ("蓝色玩具车", "黄色滑块")),
    ),
    "physics": (
        ("侧面固定镜头拍摄{item}自由落下，在接触木桌后轻微反弹并逐渐停住。",
         "检查先接触后反弹，检查有无穿桌、悬浮或无故加速。", ("橡胶球", "乒乓球")),
    ),
    "aesthetics": (
        ("为{item}拍一个写实产品短片，使用柔和侧光和简洁背景，主体保持清晰。",
         "评估主体与背景分离、曝光和构图，保留有意的柔和质感。", ("陶瓷杯", "玻璃水瓶")),
    ),
    "av_sync": (
        ("固定近景拍摄用小锤敲击{item}三次，每次接触发出一个清晰声音，无背景音乐。",
         "逐次核对可见接触和声音起点，区分缺失的声音和提前或滞后的声音。", ("金属碗", "木板")),
    ),
}


def generate_cases():
    return [
        {"case_id": f"{focus}-{index:02d}", "focus": focus,
         "prompt": prompt.format(item=item), "check": check}
        for focus, templates in TEMPLATES.items()
        for prompt, check, items in templates
        for index, item in enumerate(items, 1)
    ]


def load_cases(path):
    return validate_cases(json.loads(path.read_text(encoding="utf-8-sig")))


def validate_cases(cases):
    if not isinstance(cases, list) or not cases:
        raise ValueError("用例文件必须包含非空 JSON 数组")
    seen = set()
    for case in cases:
        fields = ("case_id", "focus", "prompt", "check")
        if not isinstance(case, dict) or any(
            not isinstance(case.get(key), str) or not case[key].strip() for key in fields
        ):
            raise ValueError("每条用例都需要非空的 case_id、focus、prompt、check")
        case_id = case["case_id"]
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", case_id) or case_id in seen:
            raise ValueError(f"无效或重复的 case_id：{case_id}")
        if case["focus"] not in RUBRIC:
            raise ValueError(f"未知重点维度：{case['focus']}")
        if "category" in case:
            validate_category(case["category"])
        if "expects_audio" in case and type(case["expects_audio"]) is not bool:
            raise ValueError("expects_audio 须为布尔值")
        if "criteria" in case:
            validate_rules(case["criteria"])
        seen.add(case_id)
    return cases


def validate_category(category):
    if not isinstance(category, str) or category not in CATEGORIES:
        raise ValueError("未知画风分类")
    return category


def validate_rules(rules):
    if not isinstance(rules, list) or not 1 <= len(rules) <= 18:
        raise ValueError("专项用例须包含 1–18 条判据")
    seen = set()
    for rule in rules:
        if not isinstance(rule, dict) or set(rule) != {"id", "dimension", "check", "weight", "critical"}:
            raise ValueError("专项判据字段不完整")
        ident, dimension, check = (rule[key] for key in ("id", "dimension", "check"))
        if (not isinstance(ident, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", ident)
                or ident in seen or not isinstance(dimension, str) or dimension not in RUBRIC
                or not isinstance(check, str) or not check.strip() or len(check) > 600
                or type(rule["weight"]) is not int or not 1 <= rule["weight"] <= 5
                or type(rule["critical"]) is not bool):
            raise ValueError("专项判据有无效的 ID、维度、说明、权重或关键标记")
        seen.add(ident)


def write_json(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def main():
    parser = argparse.ArgumentParser(description="生成视频评测用例")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        cases = generate_cases()
        write_json(args.output, cases)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"{exc}\n")
    print(f"已生成 {len(cases)} 条用例 → {args.output}")


if __name__ == "__main__":
    main()
