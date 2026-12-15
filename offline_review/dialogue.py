import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from .fixtures import LEVELS
from .language import ModelUnavailable


def statistics_reply(stats, summarize):
    phrases = [
        f"当前记录 {stats['current_records']} 条", f"可统计版本 {stats['versions']} 个",
        f"我的已确认建议 {stats['annotations']} 条", f"我已复核的不同版本 {stats['reviewed_versions']} 个",
    ]
    text = "，".join(phrases) + "。"
    if summarize:
        try:
            summary = summarize("\n".join(phrases))
        except (TimeoutError, ModelUnavailable):
            text += "（本机模型不可用，显示数据库统计。）"
        else:
            # Only punctuation and connectors may be added to the SQL facts.
            compact = re.sub(r"[:：\s]", "", summary)
            facts = [p.replace(" ", "") for p in phrases]
            rest = compact
            for fact in facts:
                rest = rest.replace(fact, "", 1)
            if all(fact in compact for fact in facts) and re.fullmatch(
                    r"(?:[，。；、,.;]|其中|共|目前|累计|本人|已|以及)*", rest):
                text = summary
            else:
                text += "（模型摘要未通过核对，显示数据库统计。）"
    states = stats["states"]
    start = datetime.fromisoformat(stats["started_at"]).astimezone(timezone(timedelta(hours=8)))
    text += (f"\n版本最后状态：待发布 {states['PENDING']}，已发布 {states['PUBLISHED']}，已隔离 {states['QUARANTINED']}。"
             f"\n版本统计包含 {start:%Y-%m-%d %H:%M:%S}（北京时间）启用时已有的记录及后续版本。此前已覆盖的版本不可统计。")
    if stats["unversioned"]:
        text += f"\n我的建议中有 {stats['unversioned']} 条原版本未知，仅计入建议总数。"
    return {"kind": "statistics", "statistics": stats, "text": text}


def clarification(text):
    return {"kind": "clarification", "text": text}


FIELD_ALIASES = {
    "斜距": ("distanceToDeviceM", "slant_range_m"),
    "径向速度": "radial_speed_m_s", "速度": "speed", "航向": "heading", "高度": "altitudeM", "纬度": "latitude",
    "经度": "longitude", "目标类型": "target_type", "机型": "aircraft_type",
    "置信度": "confidence", "来源站": "reportingStation", "雷达": "sourceRadarTargets",
    "光电": "sourceOpticTargets", "无线电": "sourceRadioSignalEntitys",
    "频谱": "sourceRadioPhotoTargetEntitys", "计划编号": "plan_id",
    "防御中心": "defense_center", "防区编号": "zone_id", "防护区": "protected_zone",
    "行动状态": "action_status", "工作模式": "work_mode", "模式": "mode",
}


def field_reply(message, context):
    if context is None:
        return {**clarification("未找到该目标的记录，请检查目标 ID。"), "status": "missing_record"}
    sections = {"融合输入": context["fusion"], "当前作战要素": context["operation"]}

    def keys(value):
        if isinstance(value, dict):
            return set(value) | set().union(*(keys(item) for item in value.values()))
        if isinstance(value, list):
            return set().union(*(keys(item) for item in value))
        return set()

    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", message)
    explicit = set(tokens) & keys(sections)
    all_operation = bool(re.search(
        r"(?:全部|所有|完整).{0,8}作战要素|作战要素(?:的)?(?:全部|所有|完整)?(?:上下文|字段|信息|报文)?(?:是什么|有哪些|详情|$|[？?])", message))
    all_fusion = bool(re.search(
        r"融合输入|目标信息|原始输入|(?:全部|所有|完整)(?:的)?(?:目标|融合)(?:输入|字段|数据)", message)
        or (not all_operation and re.search(r"(?:全部|所有|完整)(?:的)?(?:输入|字段|数据)", message)))
    operation_named = "作战要素" in message
    fusion_named = bool(re.search(r"融合输入|目标信息|原始输入", message))
    category = ("当前作战要素" if operation_named and not fusion_named else
                "融合输入" if fusion_named and not operation_named else None)
    remainder = re.split(r"字段值(?:是|为)", message, maxsplit=1)[0] if explicit else message
    requested = set(explicit)
    for alias, field_names in sorted(FIELD_ALIASES.items(), key=lambda item: -len(item[0])):
        if alias in remainder:
            requested.update((field_names,) if isinstance(field_names, str) else field_names)
            remainder = remainder.replace(alias, "")
    if not requested and re.search(r"字段值|取值", message):
        requested = {token for token in tokens if len(token) > 1}

    def pick(value):
        if isinstance(value, dict):
            fields = {}
            for key, child in value.items():
                if key in requested or re.search(
                        rf"(?<![A-Za-z0-9_]){re.escape(key)}(?![A-Za-z0-9_])", message, re.I):
                    fields[key] = pick(child) or child
                else:
                    nested = pick(child)
                    if nested:
                        fields[key] = nested
            return fields
        if isinstance(value, list):
            return [item for child in value if (item := pick(child))]
        return None

    selected = {name: fields for name, document in sections.items() if document is not None
                if category is None or name == category
                if (fields := pick(document))}
    if not selected or re.search(r"全部|所有|完整", message):
        selected = {name: value for name, value in sections.items() if value is not None
                    and (category is None or name == category)
                    and ((name == "融合输入" and all_fusion) or (name == "当前作战要素" and all_operation))}
    missing = sorted(requested - keys(selected))
    other_fields = keys({name: value for name, value in sections.items() if name != category}) if category else set()
    mismatched = sorted(set(missing) & other_fields)
    unknown_field = not requested and not (all_fusion or all_operation) and "字段" in message
    def has_value(value):
        if isinstance(value, dict):
            return any(has_value(item) for item in value.values())
        if isinstance(value, list):
            return any(has_value(item) for item in value)
        return value is not None

    text = (f"目标 {context['target_id']}，来源站 {context['station']}，融合输入时间戳 "
            f"{context['event_ms']}；当前作战要素生效时间戳 "
            f"{context['operation_effective_ms'] if context['operation'] is not None else '无'}。")
    if selected:
        text += "\n" + "；".join(f"{name}：{len(value)} 个顶层字段" for name, value in selected.items()) + "。"
        text += "展开查看字段表或原始 JSON。" if all_operation or all_fusion else "字段值见下方表格。"
        if not has_value(selected):
            text += "\n所查字段存在，但值为空。"
        if missing:
            text += "\n指定类别中未找到字段：" + "、".join(missing) + "。"
            if mismatched:
                text += "其中 " + "、".join(mismatched) + " 存在于其他类别。"
    elif unknown_field:
        text += "记录存在，但没有找到所问字段。"
    elif not requested and not (all_fusion or all_operation):
        text += "未识别要查询的字段或数据类别，请指出字段名、融合输入或作战要素。"
    elif category == "当前作战要素" and context["operation"] is None:
        text += "未找到当前已生效的作战要素快照。"
    elif mismatched:
        text += "指定类别中没有字段：" + "、".join(mismatched) + "；该字段存在于其他类别。"
    else:
        text += "记录存在，但未找到所问字段：" + "、".join(missing) + "。"
    status = ("missing_field" if not selected and unknown_field
              else "unsupported" if not selected and not requested and not (all_fusion or all_operation)
              else "missing_category" if not selected and category == "当前作战要素" and context["operation"] is None
              else "category_mismatch" if not selected and mismatched
              else "missing_field" if not selected else "field_empty" if not has_value(selected)
              else "partial" if missing else "ok")
    return {"kind": "answer", "text": text, "target_id": context["target_id"],
            "station": context["station"], "event_ms": context["event_ms"],
            "operation_effective_ms": context["operation_effective_ms"], "fields": selected,
            "missing_fields": missing, "full_query": all_operation or all_fusion,
            "summary_only": (all_operation or all_fusion) and not re.search(r"全部|所有|完整", message),
            "status": status}


def list_records(parsed, page, current, records):
    target_id = parsed.target_ids[0] if parsed.target_ids else None
    if target_id is None and parsed.page_reference:
        selected = page or current
        if selected is None:
            return clarification("请打开一条评估记录，或输入目标编号。")
        target_id = selected.target_id

    records = [r for r in records
               if (target_id is None or r.target_id == target_id)
               and (parsed.evaluated_at is None or (r.evaluated_at and r.evaluated_at.startswith(parsed.evaluated_at)))]
    target_ids = list(dict.fromkeys(r.target_id for r in records))
    if not records:
        text = "没有找到符合条件的评估记录。请检查目标编号或评估时间。"
    elif target_id:
        text = f"目标 {target_id} 有 {len(records)} 条符合条件的评估记录。"
    else:
        text = (f"找到 {len(target_ids)} 个目标，共 {len(records)} 条评估记录。"
                f"目标 ID 为 {'、'.join(target_ids)}。")
    return {"kind": "records", "text": text, "target_ids": target_ids,
            "records": [r.source() for r in records]}


def list_target_ids(state, parsed, page, current, records):
    has_filter = parsed.target_ids or parsed.evaluated_at or parsed.page_reference or parsed.all_targets
    previous = state.get("listed_target_ids") if not has_filter else None
    if previous is None:
        result = list_records(parsed, page, current, records)
        if result["kind"] != "records":
            return result
        target_ids = result["target_ids"]
    else:
        target_ids = previous

    if target_ids:
        text = f"目标 ID 为 {'、'.join(target_ids)}。"
    elif previous is not None:
        text = "上一条记录查询没有匹配项，没有可列出的目标 ID。"
    else:
        text = "没有找到符合条件的目标。"
    return {"kind": "target_ids", "text": text, "target_ids": target_ids}


def resolve(parsed, page, current, records, proposal=False):
    if parsed.target_ids:
        target_id = parsed.target_ids[0]
        named = next((record for record in records if record.record_id == target_id), None)
        if named:
            return ([named] if not parsed.evaluated_at or
                    (named.evaluated_at and named.evaluated_at.startswith(parsed.evaluated_at)) else [])
        pinned = page if page and page.target_id == target_id else None
    else:
        pinned = page if parsed.page_reference else (current or page)
        target_id = pinned.target_id if pinned else None
    if target_id is None:
        return []
    candidates = [r for r in records if r.target_id == target_id]
    if parsed.evaluated_at:
        return [r for r in candidates if r.evaluated_at and r.evaluated_at.startswith(parsed.evaluated_at)]
    if parsed.target_ids and (not proposal or pinned is None):
        return candidates
    return [pinned]


def ask_for_record(pending, record_by_id):
    if pending["options"]:
        return {
            "kind": "choose_record",
            "text": "找到多次评估，请选择要标注的记录。",
            "options": [record_by_id[record_id].source() for record_id in pending["options"]],
        }
    return clarification("请打开一条评估记录，或输入目标编号。")


def proposal_reply(state, pending, record_by_id):
    state["pending"] = pending
    record = record_by_id.get(pending["record_id"])
    if record is None:
        return ask_for_record(pending, record_by_id)
    if record.level is None:
        state.pop("pending")
        return clarification("已隔离记录的原文不可读取，无法生成复核草稿。")
    state["record_id"] = record.record_id
    state["target_id"] = record.target_id
    pending["version"] = record.version
    level = pending["level"]
    if not level and pending.get("score") is not None:
        level = record.adoption["level"] if record.adoption else record.level
    if level not in LEVELS:
        return clarification("请输入 1 至 5 的整数作为建议等级。")
    if not pending["note"]:
        return clarification("请在复核区填写理由，或输入「理由是……」。也可以先继续提问。")
    state.pop("pending")
    return {
        "kind": "draft",
        "text": "请核对变更和理由，点击或输入「确认复核」后在本人离线记录中生效。",
        "draft": {
            "draft_id": uuid4().hex,
            **record.source(),
            "original_reason": record.reason,
            "proposed_level": pending["level"],
            "proposed_score": pending.get("score"),
            "reason": pending["note"],
        },
    }


def continue_proposal(state, pending, parsed, page, current, records, record_by_id):
    if parsed.selector_only and pending["record_id"]:
        return clarification("要换目标或评估时间，请重新输入完整的复核建议。")
    if not pending["record_id"] and (parsed.selector_only or not pending["options"]):
        if pending["options"]:
            candidates = [record_by_id[record_id] for record_id in pending["options"]]
            candidates = [r for r in candidates
                          if (not parsed.target_ids or r.target_id in parsed.target_ids)
                          and (not parsed.evaluated_at or (r.evaluated_at and r.evaluated_at.startswith(parsed.evaluated_at)))]
        else:
            candidates = resolve(parsed, page, current, records, proposal=True)
        if candidates:
            pending["record_id"] = candidates[0].record_id if len(candidates) == 1 else None
            pending["options"] = [r.record_id for r in candidates] if len(candidates) > 1 else []
        elif parsed.selector_only:
            return ask_for_record(pending, record_by_id)
    if parsed.level:
        pending["level"] = parsed.level
    if parsed.score is not None:
        pending["score"] = parsed.score
    if parsed.note:
        pending["note"] = parsed.note
    return proposal_reply(state, pending, record_by_id)


def reply(state, message, page_record_id, selected_record_id, records, parsed, interpret_extra=None,
          target_context=None):
    record_by_id = {record.record_id: record for record in records}
    page = record_by_id.get(page_record_id)
    current = record_by_id.get(state.get("record_id"))
    page_changed = "page_record_id" in state and page_record_id != state["page_record_id"]
    state["page_record_id"] = page_record_id
    pending = state.get("pending")
    command = message.rstrip("。！!")
    resume = command in ("继续", "继续复核", "继续刚才的操作")
    if resume and not pending:
        return clarification("当前没有待完成的复核。")
    if parsed.intent == "invalid_proposal":
        return clarification("请仅填写一个 0 至 100 的建议分数，可含小数。如填写等级，请输入 1 至 5 的整数。")
    if selected_record_id:
        if pending is None:
            return clarification("当前没有待选择的草稿，请重新输入复核建议。")
        if selected_record_id not in pending["options"]:
            return ask_for_record(pending, record_by_id)
        pending.update(record_id=selected_record_id, options=[])
        return proposal_reply(state, pending, record_by_id)

    if len(parsed.target_ids) > 1:
        return clarification("请一次指定一个目标编号。")

    grade_reply = ((parsed.level or parsed.score is not None) and parsed.intent in ("unknown", "propose") and not (
        parsed.target_ids or parsed.evaluated_at or parsed.page_reference))
    selecting = pending and not pending["record_id"] and parsed.selector_only
    if pending and (resume or selecting or grade_reply or (parsed.intent == "unknown" and parsed.note)):
        if pending["record_id"]:
            bound = record_by_id.get(pending["record_id"])
            if bound is None or bound.version != pending.get("version"):
                state.pop("pending")
                return clarification("原记录已更新，请重新核对并输入完整建议。")
        if resume:
            return proposal_reply(state, pending, record_by_id)
        return continue_proposal(state, pending, parsed, page, current,
                                 records, record_by_id)

    if pending and parsed.intent == "propose":
        return clarification("还有待完成的复核。请先继续复核或取消复核，再开始新建议。")

    if parsed.intent == "unknown" and parsed.selector_only:
        parsed = replace(parsed, intent="level")
    if parsed.intent == "unknown" and interpret_extra:
        intent = interpret_extra(message)
        if intent in ("level", "reason", "records"):
            if len(parsed.target_ids) > 1:
                return clarification("请一次指定一个目标编号。")
            parsed = replace(parsed, intent=intent)

    if parsed.intent == "unknown":
        if pending and not (parsed.target_ids or parsed.page_reference):
            return clarification("这条消息没有写入复核理由。要补充理由请使用复核区，或输入「理由是……」。也可继续提问或取消复核。")
        if (parsed.target_ids or parsed.page_reference or parsed.conversation_reference or page_changed
                or state.get("target_id") or target_context is not None
                or any(alias in message for alias in FIELD_ALIASES)
                or re.search(r"[A-Za-z_][A-Za-z0-9_]*.*(?:字段值|取值|是多少)", message)):
            if (target_context is None and not parsed.target_ids and
                    ((parsed.page_reference and page is None)
                     or (parsed.conversation_reference and not state.get("target_id") and not page_changed)
                     or not (page or current))):
                return clarification("请先选择一条评估记录，或输入目标 ID。")
            result = field_reply(message, target_context)
            if target_context is not None:
                state["target_id"] = target_context["target_id"]
                match = (page if page and page.target_id == target_context["target_id"]
                         and (parsed.page_reference or page_changed) else next(
                             (record for record in records if record.target_id == target_context["target_id"]), None))
                state["record_id"] = match.record_id if match else None
            elif page_changed and page and not parsed.target_ids:
                state["target_id"] = page.target_id
                state["record_id"] = page.record_id
            return result
        return clarification("可以按目标 ID 查询融合输入、当前作战要素、评估记录、等级或理由，也可以输入复核建议。")

    if parsed.intent == "records":
        result = list_records(parsed, page, current, records)
        if result["kind"] == "records":
            state["listed_target_ids"] = result["target_ids"]
        return result

    if parsed.intent == "statistics":
        if parsed.target_ids or parsed.evaluated_at:
            return clarification("当前仅支持全局统计，请输入「复核统计」。")
        return {"kind": "statistics"}

    if parsed.intent == "target_ids":
        return list_target_ids(state, parsed, page, current, records)

    if page_changed and page:
        parsed = replace(parsed, page_reference=True)
    candidates = resolve(parsed, page, current, records, proposal=parsed.intent == "propose")
    if not candidates and (parsed.target_ids or parsed.evaluated_at):
        return clarification("没有找到符合条件的记录。请检查目标编号或评估时间。")

    if parsed.intent == "propose":
        return proposal_reply(state, {
            "record_id": candidates[0].record_id if len(candidates) == 1 else None,
            "options": [r.record_id for r in candidates] if len(candidates) > 1 else [],
            "level": parsed.level,
            "note": parsed.note,
            "score": parsed.score,
        }, record_by_id)

    if not candidates:
        return clarification("请打开一条评估记录，或输入目标编号。")
    record = candidates[0]
    state["record_id"] = record.record_id
    state["target_id"] = record.target_id
    source = record.source()
    if parsed.intent == "history":
        return {"kind": "history", "source": source}
    if record.level is None:
        return clarification("已隔离记录的原文不可读取，无法回答。")
    if parsed.intent == "level":
        text = f"原评估等级为{record.level}。"
        if record.adoption:
            text = f"正式复核等级为{record.adoption['level']}。" + text
        if record.pending_adoption:
            text += f"本人建议等级为{record.proposed_level}，尚未采纳。"
        return {"kind": "answer", "text": text, "source": source}
    source["reason"] = record.reason
    if record.reason:
        sentence, punctuation, _ = record.reason.partition("。")
        text = sentence + punctuation
    else:
        text = "这条记录没有保存评估理由。"
    return {"kind": "answer", "text": text, "source": source}
