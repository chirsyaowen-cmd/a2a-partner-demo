"""Private two-question shortlists over the last synchronized public cards."""
import json
import re
import unicodedata

import discovery_store as state
import mandate


STAGES = ("种子轮", "天使轮", "A 轮", "成长期")
SECTORS = ("工业 AI", "企业软件", "农业科技")
PILOT = "帮我找到愿意试用产品的工厂"
FUNDRAISE = "帮我找下一轮融资"
PAID = "已经有工厂付费"
TRIAL = "已经有工厂试用"
RENEWAL = "已有客户续费"
PROGRESS = (PAID, TRIAL, RENEWAL)

# Structured public tags carry the owner's assertion. Legacy summaries have to
# contain a complete affirmative statement before they can supply equivalent evidence.
ALIASES = {
    "种子轮": ("Seed", "种子期"),
    "工业 AI": ("工业人工智能",),
    PILOT: ("引荐工厂试点客户", "介绍工厂试用", "帮忙对接工厂试点", "引荐试用工厂", "能介绍工厂", "引荐试点工厂", "对接工厂试点", "介绍愿意试用的工厂", "能介绍愿意试用产品的工厂"),
    FUNDRAISE: ("对接下一轮融资", "后续融资引荐", "协助下一轮融资", "引荐下一轮投资人", "帮你找下一轮融资", "擅长帮你找下一轮融资", "下一轮融资引荐"),
    PAID: ("已有付费工厂", "工厂已付费", "已有工厂付费"),
    TRIAL: ("工厂已开始试用", "已有工厂试用"),
}
COUNT = r"(?:[一二三四五六七八九十两多几\d]+家)?"
ASSERTIONS = {
    PAID: rf"(?:我们)?(?:已经|目前|现在)?(?:已经有|已有|有){COUNT}工厂(?:客户)?(?:已经|已|开始)?(?:付费|付款)(?:使用(?:产品)?)?|"
          rf"{COUNT}工厂(?:客户|试点)?(?:已经|已)(?:付费|付款)(?:使用(?:产品)?)?|(?:我们)?(?:已有|有){COUNT}付费工厂(?:客户)?",
    TRIAL: rf"(?:我们)?(?:已经有|已有|有){COUNT}工厂(?:已经|正在|开始|已)?(?:试用|试点)(?:我们的产品|产品)?",
    RENEWAL: r"(?:我们)?(?:已经有|已有|有)(?:[一二三四五六七八九十两\d]+家)?客户(?:已|已经)?续费",
    PILOT: r"(?:我|我们)?(?:可以|能|擅长)?(?:帮你|帮团队|帮创业者)?(?:介绍|引荐|对接|找到)(?:愿意试用(?:产品)?的工厂|工厂试点客户|试点工厂|工厂试用)",
    FUNDRAISE: r"(?:我|我们)?(?:可以|能|擅长)?(?:帮你|帮忙|协助|帮助)?(?:找|对接|引荐)?(?:下一轮融资|下一轮投资人)",
}


def norm(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def canonical(text):
    return NAMES.get(norm(text), text.strip())


NAMES = {norm(key): key for key in (*STAGES, *SECTORS, *PROGRESS)}
NAMES.update({norm(word): key for key, variants in ALIASES.items() for word in (key, *variants)})


def public_info(value):
    if not isinstance(value, dict) or value.keys() - {"title", "progress"}:
        raise ValueError("请核对公开的项目名称和进展。")
    title = value.get("title", "")
    progress = value.get("progress", [])
    if not isinstance(title, str) or len(title.strip()) > 100:
        raise ValueError("公开项目名称最多 100 字。")
    if (not isinstance(progress, list) or len(progress) > 20 or
            any(not isinstance(item, str) or not 1 <= len(item.strip()) <= 100 for item in progress)):
        raise ValueError("请选择已经发生、愿意公开的项目进展。")
    return dict(title=title.strip(), progress=list(dict.fromkeys(item.strip() for item in progress)))


def choices(scope, cards, settings, saved):
    founder = scope != "investor"
    groups = {"stages": list(STAGES), "sectors": list(SECTORS)}
    if founder:
        groups.update(support=[PILOT, FUNDRAISE], cases=[])
    else:
        groups["progress"] = list(PROGRESS)
    for key in ("stages", "sectors"):
        groups[key].extend(settings.get("fields", {}).get(key, []))
    for card in cards:
        for key in ("stages", "sectors", "support") if founder else ("stages", "sectors"):
            groups[key].extend(card["fields"][key])
        if founder:
            groups["cases"].extend(c["sector"] for c in card.get("funding", {}).get("cases", []))
        else:
            groups["progress"].extend(card.get("project_info", {}).get("progress", []))
    for item in saved["required"] + saved["priorities"]:
        field, value = item.split(":", 1)
        groups[field].append(value)
    options = {}
    for field, values in groups.items():
        for value in values:
            value = canonical(value)
            label = value
            if founder and field in ("stages", "sectors"):
                label = "投" + value
            if field == "cases":
                label = "投过" + value + "项目"
            options[f"{field}:{value}"] = label
    return options


def evidence(card, condition):
    field, wanted = condition.split(":", 1)
    if field == "cases":
        values = [(c["sector"], c["name"]) for c in card.get("funding", {}).get("cases", [])]
    else:
        tags = card.get("project_info", {}).get("progress", []) if field == "progress" else card["fields"][field]
        values = [(v, v) for v in tags]
    if field in ("support", "progress") and wanted in ASSERTIONS:
        for sentence in re.split(r"[。！？；;\n]", card["summary"]):
            if re.search(r"如果|假如|希望|计划|目标|预计|争取|尚未|还没|不再|并未|是否|尚无|未能|并非", sentence):
                continue
            for clause in re.split("[，,]", sentence):
                clause = clause.strip()
                if clause and re.fullmatch(ASSERTIONS[wanted], clause):
                    return clause
    for tag, quote in values:
        if norm(canonical(tag)) == norm(wanted):
            return quote
    return None


def declared_stage_conflict(card, required, proof):
    stages = card["fields"]["stages"]
    if not stages or any(canonical(value) not in STAGES for value in stages):
        return ""
    for key in required:
        if key.startswith("stages:") and key.split(":", 1)[1] in STAGES and not proof[key]:
            return "要求" + key.split(":", 1)[1] + "，对方公开的阶段为" + "、".join(stages) + "。"
    return ""


def rank(cards, settings, rules, options, ignored):
    ranked, pending, outside = [], [], []
    for card in cards:
        if card["id"] in ignored:
            continue
        info = card.get("project_info", {})
        name = info.get("title") or card["name"]
        if card["kind"] == "project" and not info.get("title"):
            name = card["summary"].split("。")[0][:42] or card["name"] + "的项目"
        proof = {item: evidence(card, item) for item in rules["required"] + rules["priorities"]}
        funding, hard_conflict, funding_reason = mandate.compare(settings.get("answers", {}), card.get("funding", {}))
        missing = [options[key] for key in rules["required"] if not proof[key]]
        matched = [(n, key) for n, key in enumerate(rules["priorities"], 1) if proof[key]]
        row = dict(id=card["id"], name=name, owner=card["name"], summary=card["summary"], funding=funding_reason,
                   required=[options[k] for k in rules["required"] if proof[k]], manual=False)
        stage_conflict = declared_stage_conflict(card, rules["required"], proof)
        own_amount = settings.get("answers", {}).get("amount") or {}
        if own_amount.get("strict") and funding[0] == 1:
            missing.append("单笔金额符合硬性范围")
        if hard_conflict or stage_conflict:
            outside.append(dict(row, reason=stage_conflict or funding_reason))
        elif missing:
            pending.append(dict(row, reason="尚未确认必备条件：" + "、".join(missing)))
        else:
            if matched:
                n, key = matched[0]
                label = options[key]
                if key == "support:" + PILOT:
                    reason = name + "能帮你找工厂试用"
                elif key == "support:" + FUNDRAISE:
                    reason = name + "能帮你对接下一轮融资"
                else:
                    reason = label
                row["reason"] = f"第 {n} 优先 · {reason}。对方公开资料：「{proof[key]}」。"
            elif rules["priorities"]:
                row["reason"] = "已选优先事项暂无公开依据。"
            else:
                row["reason"] = "符合已选必备条件。" if rules["required"] else "已发布资料，可进一步了解。"
            if funding[0] == 0 or funding[1] == 0:
                row["reason"] += "同等优先级下，" + funding_reason
            order = tuple(0 if proof[key] else 1 for key in rules["priorities"])
            ranked.append((order, funding, norm(name), card["id"], row))
    eligible = [item[-1] for item in sorted(ranked)]
    manual = {key: i for i, key in enumerate(rules["manual"])}
    positions = [i for i, row in enumerate(eligible) if row["id"] in manual]
    ordered = sorted((eligible[i] for i in positions), key=lambda r: manual[r["id"]])
    for i, row in zip(positions, ordered):
        row["manual"] = row["id"] != eligible[i]["id"]
        eligible[i] = row
    return dict(eligible=eligible, pending=sorted(pending, key=lambda r: r["id"]), outside=outside)


def load(db, scope):
    row = db.execute("SELECT * FROM shortlists WHERE scope=?", (scope,)).fetchone()
    return dict(required=json.loads(row["required"]), priorities=json.loads(row["priorities"]),
                manual=json.loads(row["manual"]), revision=row["revision"]) if row else dict(
                    required=[], priorities=[], manual=[], revision=0)


def selections(value, options):
    if (not isinstance(value, list) or len(value) > 30 or any(not isinstance(k, str) or k not in options for k in value)
            or len(set(value)) != len(value)):
        raise ValueError("请在可选条件中选择，每问最多 30 项。")
    return value


def workspace_list(db, scope, owner, settings, change=None):
    kind = "project" if scope == "investor" else "investor"
    cards = [c for c in state.cards(db) if c["active"] and c["kind"] == kind and c["owner_id"] != owner]
    ignored = {row[0] for row in db.execute("SELECT peer_id FROM discovery_matches WHERE scope=? AND ignored=1", (scope,))}
    rules = load(db, scope)
    options = choices(scope, cards, settings, rules)
    result = rank(cards, settings, rules, options, ignored)
    if change is not None:
        if type(change.get("revision")) is not int or change["revision"] != rules["revision"]:
            raise ValueError("名单条件已在另一处修改，请刷新后再试。")
        if "manual" in change:
            order = change["manual"]
            ids = [r["id"] for r in result["eligible"]]
            if (not isinstance(order, list) or any(not isinstance(k, str) for k in order)
                    or (order and (sorted(order) != sorted(ids) or ids != change.get("previous")))):
                raise ValueError("入选名单已变化，请刷新后再调整顺序。")
            rules["manual"] = order
        else:
            required = selections(change.get("required"), options)
            priorities = selections(change.get("priorities"), options)
            if set(required) & set(priorities):
                raise ValueError("同一条件只需选作必备或优先之一。")
            if set(required) != set(rules["required"]) or priorities != rules["priorities"]:
                rules["manual"] = []
            rules.update(required=required, priorities=priorities)
        rules["revision"] += 1
        db.execute("""INSERT INTO shortlists VALUES(?,?,?,?,?) ON CONFLICT(scope) DO UPDATE SET
                      required=excluded.required,priorities=excluded.priorities,manual=excluded.manual,revision=excluded.revision""",
                   (scope, state.dump(rules["required"]), state.dump(rules["priorities"]),
                    state.dump(rules["manual"]), rules["revision"]))
        result = rank(cards, settings, rules, options, ignored)
    return dict(scope=scope, **rules, **result, options=options)
