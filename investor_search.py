"""从创业者核对过的条件筛选模拟投资人。"""
import json

from clarifications import model_json
from memory_demo import ROOT


PROFILES = json.loads((ROOT / "examples/investors.json").read_text())["investors"]
FIELDS = {"stages": "融资阶段", "sectors": "项目行业", "support": "希望获得的帮助"}
OPTIONS = {field: sorted({value for profile in PROFILES for value in profile[field]})
           for field in FIELDS}


def suggest(introduction, preference):
    result = model_json(
        "从创业者确认的项目介绍及偏好中提取融资阶段、行业和希望获得的帮助。"
        "只提取当前明确表达的需求，历史情况不算。输出 JSON，键为 stages、sectors、support，"
        "每项为一个字符串。意思一致时使用候选词，超出候选词时保留用户原词，未明确时填空字符串。",
        {"项目介绍": introduction, "偏好": preference, "候选词": OPTIONS},
    )
    if not any(isinstance(result.get(field), str) and result[field].strip() for field in FIELDS):
        raise ValueError("未能提取明确条件，请直接填写融资阶段、行业或所需帮助。")
    return {field: result[field].strip() if isinstance(result.get(field), str) else "" for field in FIELDS}


def normalize(value):
    return "".join(value.casefold().split())


def search(criteria, endpoints):
    if not isinstance(criteria, dict):
        raise ValueError("请先核对筛选条件。")
    terms = {}
    for field in FIELDS:
        value = criteria.get(field, "")
        if not isinstance(value, str) or len(value) > 200:
            raise ValueError("每项条件请填写 200 字以内的文字。")
        if value.strip():
            terms[field] = normalize(value)
    if not terms:
        raise ValueError("请至少填写一项条件。")
    matches = []
    for profile in PROFILES:
        reasons = []
        for field, term in terms.items():
            match = next((v for v in profile[field] if normalize(v) == term), None)
            if match is None:
                break
            reasons.append(f"{FIELDS[field]}符合：{match}")
        else:
            matches.append(dict(id=profile["id"], name=profile["name"], reasons=reasons,
                                preference=profile["preference"], reachable=profile["id"] in endpoints))
    return matches
