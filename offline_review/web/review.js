"use strict";

const byId = (id) => document.getElementById(id);
const messages = byId("messages");
const promptBox = byId("prompt");
const inspection = byId("inspection");
const statusLine = byId("chat-status");
const timeFormat = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

let records = [];
const pageSize = 50;
let offset = 0;
let recordsRequest = 0;
let selected = null;
let detailRequest = 0;
let conversation = null;
let displayedDraft = null;
let busy = false;
let ready = false;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(text, action, className = "quiet") {
  const node = element("button", text, className);
  node.type = "button";
  node.addEventListener("click", action);
  return node;
}

function statusLabel(record) {
  const state = {PENDING: "待发布", PUBLISHED: "已发布", QUARANTINED: "已隔离"}[record.publication_state];
  const review = record.review_required == null ? "复核标记未知" :
    (record.review_required ? "需人工复核" : "未要求复核");
  return `原报文 · ${state || "发布状态未知"} · ${review}`;
}

function recordTime(record) {
  return record.evaluated_at ? timeFormat.format(new Date(record.evaluated_at)) : "原文不可读取";
}

function recordLabel(record) {
  return `${record.target_id} · ${recordTime(record)} · 原分数 ${record.score ?? "未知"} · ${statusLabel(record)}`;
}

function levelLabel(level) {
  const label = ["低", "中", "高"].includes(level) ? level + "（旧版）" : level;
  const node = element("span", label ?? "不可读取", "level");
  node.dataset.level = level;
  return node;
}

function recordGrade(label, level) {
  const node = element("span", undefined, "record-grade");
  node.append(element("span", label), levelLabel(level));
  return node;
}

async function request(path, body) {
  const response = await fetch(path, body === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    const failure = new Error(typeof error.detail === "string" ? error.detail : `请求失败（${response.status}）`);
    failure.status = response.status;
    throw failure;
  }
  return response.json();
}

function appendReviewGrades(node, record) {
  if (record.adoption) {
    node.append(recordGrade("离线生效等级", record.effective_level),
      element("span", "离线生效分数 " + (record.effective_score ?? "未记录"), "record-grade"),
      element("span", "已复核 · " + timeFormat.format(new Date(record.adoption.adopted_at)), "adopted"));
  }
  if (record.pending_adoption) {
    node.append(element("span", "旧建议待确认"));
    if (record.proposed_score != null) node.append(element("span", "建议分数 " + record.proposed_score));
  }
}

function reviewComparison(record) {
  const review = record.adoption;
  const table = element("table", undefined, "review-comparison");
  table.setAttribute("aria-label", "原始评估与当前离线复核");
  const head = element("thead");
  const header = element("tr");
  for (const label of ["字段", "原始评估", "当前离线复核"]) {
    const th = element("th", label);
    th.scope = "col";
    header.append(th);
  }
  head.append(header);
  const body = element("tbody");
  for (const [label, oldValue, newValue] of [
    ["等级", record.level, record.effective_level],
    ["分数", record.score, record.effective_score],
    ["复核状态", "—", "已复核"],
    ["复核时间", "—", timeFormat.format(new Date(review.adopted_at))],
    ["复核理由", "—", review.reason],
  ]) {
    const row = element("tr");
    const th = element("th", label);
    th.scope = "row";
    row.append(th, element("td", oldValue ?? "未知"), element("td", newValue ?? "未知"));
    body.append(row);
  }
  table.append(head, body);
  return table;
}

function appendComparison(node, record) {
  node.append(reviewComparison(record));
  if (record.pending_adoption) {
    node.append(element("span", "另有旧建议待确认"));
    if (record.proposed_score != null) node.append(element("span", "建议分数 " + record.proposed_score));
  }
}

function recordRows() {
  byId("record-list").replaceChildren(...records.map((record) => {
    const row = button("", () => openRecord(record.record_id), "record");
    row.dataset.recordId = record.record_id;
    row.setAttribute("aria-pressed", String(selected === record.record_id));
    const grades = element("span", undefined, "record-grades");
    grades.append(recordGrade("原评估", record.level));
    grades.append(element("span", "原分数 " + (record.score ?? "未知"), "record-grade"));
    appendReviewGrades(grades, record);
    row.append(element("strong", record.target_id),
               element("span", recordTime(record), "record-time"),
               element("span", statusLabel(record), "record-time"), grades);
    return row;
  }));
}

async function refreshRecords(start = offset) {
  const requestId = ++recordsRequest;
  const result = await request(`/v1/review/records?limit=${pageSize}&offset=${start}`);
  if (requestId !== recordsRequest) return;
  offset = start;
  records = result.records;
  byId("record-pages").hidden = !offset && !result.has_more;
  byId("prev-page").disabled = !offset;
  byId("next-page").disabled = !result.has_more;
  byId("page-number").textContent = `第 ${offset / pageSize + 1} 页`;
  recordRows();
}

for (const [id, delta] of [["prev-page", -pageSize], ["next-page", pageSize]]) {
  byId(id).addEventListener("click", () => refreshRecords(offset + delta).catch(error => {
    statusLine.textContent = error.message;
  }));
}

function reasonDetails(reason) {
  const details = element("details");
  details.append(element("summary", "查看原评估理由"),
                 element("p", reason || "这条记录没有保存评估理由。"));
  return details;
}

function annotationSummary(annotation) {
  const source = annotation.source;
  const original = source
    ? `${timeFormat.format(new Date(source.evaluated_at))} · 版本 ${source.version} · 原评估 ${source.level} · 原分数 ${source.score ?? "未知"} · ${source.reason || "未保存原理由"}`
    : "历史建议 · 原版本未知";
  const legacy = annotation.level_format === "legacy" ? "（旧版）" : "";
  const accepted = annotation.adopted_at ? " · 确认于 " + timeFormat.format(new Date(annotation.adopted_at)) : " · 未生效";
  const entry = element("div", undefined, "review-entry");
  entry.append(element("p", original),
    element("p", `复核于 ${timeFormat.format(new Date(annotation.saved_at))} · 等级 ${annotation.proposed_level}${legacy}${annotation.inherited_level ? "（沿用）" : ""} · 建议分数 ${annotation.proposed_score ?? "未提议"}${accepted}`),
    element("p", "复核理由 · " + annotation.reason));
  return entry;
}

function adoptionPanel(record, suggestion) {
  const panel = element("div", undefined, "confirmation");
  panel.append(element("strong", "旧建议待确认"),
    element("p", `确认后等级 ${suggestion.proposed_level} · 分数 ${suggestion.proposed_score ?? record.effective_score ?? "未知"} · ${suggestion.reason}`),
    button("核对旧建议", () => sendTurn({message: "核对待采纳建议"}, "核对待采纳建议")));
  return panel;
}

async function openRecord(recordId) {
  const requestId = ++detailRequest;
  selected = recordId;
  byId("global-mode").disabled = !recordId;
  recordRows();
  const record = records.find((entry) => entry.record_id === recordId);
  byId("scope").textContent = record ? `当前记录 · ${recordLabel(record)}` : "全局提问";
  inspection.hidden = !recordId;
  if (!recordId) return;
  inspection.replaceChildren(element("p", "正在读取记录…"));

  try {
    const detail = await request("/v1/review/records/" + encodeURIComponent(recordId));
    if (requestId !== detailRequest) return;
    byId("scope").textContent = "当前记录 · " + recordLabel(detail.record);
    const summary = element("div", undefined, "review-summary");
    const items = [summary];
    const accepted = detail.record.adoption;
    if (accepted) {
      appendComparison(summary, detail.record);
    } else {
      summary.append(recordGrade("原始等级", detail.record.level));
      appendReviewGrades(summary, detail.record);
      items.push(element("p", "尚未复核，当前沿用原评估。", "muted"));
    }
    items.push(reasonDetails(detail.record.reason));
    const latest = detail.annotations.find(a => a.source?.version === detail.record.version);
    if (latest && latest.draft_id !== accepted?.draft_id && latest.level_format === "numeric") {
      items.push(adoptionPanel(detail.record, latest));
    }
    if (detail.annotations.length) {
      const history = element("details");
      history.append(element("summary", `我的复核历史（${detail.annotations.length}）`),
                     ...detail.annotations.map(annotationSummary));
      items.push(history);
    }
    inspection.replaceChildren(...items);
  } catch (error) {
    if (requestId === detailRequest) inspection.replaceChildren(element("p", error.message, "error"));
  }
}

function appendMessage(text, style) {
  const node = element("article", undefined, "message " + style);
  node.append(element("p", text));
  messages.append(node);
  messages.scrollTop = messages.scrollHeight;
  return node;
}

function showSource(node, source) {
  node.append(element("p", `来源记录 · ${recordLabel(source)} · 原评估等级 ${source.level ?? "不可读取"}`, "source"));
  if (source.adoption) appendComparison(node, source);
  else appendReviewGrades(node, source);
  if (Object.hasOwn(source, "reason") && source.reason) node.append(reasonDetails(source.reason));
}

function showRecords(node, matches) {
  const list = element("ul", undefined, "chat-records");
  for (const record of matches) {
    const item = element("li");
    const open = button(recordLabel(record), () => openRecord(record.record_id));
    item.append(open);
    if (record.adoption) {
      appendComparison(item, record);
    } else {
      open.append(recordGrade("原始等级", record.level));
      appendReviewGrades(open, record);
    }
    list.append(item);
  }
  node.append(list);
}

function showDraft(node, draft, active) {
  const card = element("div", undefined, "confirmation");
  const level = draft.effective_level ?? draft.level;
  const score = draft.effective_score ?? draft.score ?? "未知";
  card.append(element("strong", recordLabel(draft)),
    element("p", "离线等级 " + (draft.proposed_level == null ? level + "（沿用）" : level + " → " + draft.proposed_level)),
    element("p", "离线分数 " + (draft.proposed_score == null ? score + "（沿用）" : score + " → " + draft.proposed_score)),
    element("p", "原评估理由 · " + (draft.original_reason || "未保存")),
    element("p", "复核理由 · " + draft.reason));
  if (active) {
    const confirm = button("确认复核", () => sendTurn({
      message: "确认复核", confirm_draft_id: draft.draft_id,
    }, "确认复核"), "primary confirm-review");
    card.append(confirm);
  }
  node.append(card);
}

const reviewNote = byId("review-note");

function renderPending(pending) {
  const panel = byId("review-panel");
  panel.hidden = !pending;
  if (!pending) {
    reviewNote.value = "";
    return;
  }
  const hasValue = pending.level || pending.score != null;
  const editable = pending.record_id && hasValue && !pending.note;
  byId("review-bound").textContent = "待完成复核 · " + (pending.record_id || "待选记录") +
    " · 建议等级 " + (pending.level || (hasValue ? "沿用当前等级" : "待填写")) +
    " · 建议分数 " + (pending.score ?? "未提议");
  byId("review-hint").textContent = !pending.record_id ? "请先在问答区选择记录。"
    : !hasValue ? "请输入 1 至 5 的建议等级，或输入「建议分数为75」。"
    : "可在这里补充理由，也可在问答框中输入「理由是……」。普通问题不会作为理由保存。";
  reviewNote.hidden = !editable;
  byId("prepare-review").hidden = !editable;
}

byId("cancel-review").addEventListener("click", () => sendTurn({message: "取消复核"}, "取消复核"));
byId("keep-chatting").addEventListener("click", () => promptBox.focus());
byId("prepare-review").addEventListener("click", () => {
  const reason = reviewNote.value.trim();
  if (!reason) {
    statusLine.textContent = "请先填写复核理由。";
    reviewNote.focus();
    return;
  }
  const message = "理由是" + reason;
  return sendTurn({message}, message);
});

function setBusy(value) {
  busy = value;
  byId("send").disabled = value || !ready;
  byId("statistics").disabled = value || !ready;
  byId("history").disabled = value || !ready;
  byId("new-chat").disabled = value;
  document.querySelectorAll("#review-panel button, #review-note").forEach(node => { node.disabled = value; });
  statusLine.textContent = value ? "正在处理…" : "";
}

const fieldNames = {
  target_id: "目标编号", target_type: "目标类型", aircraft_type: "机型", blacklisted: "黑名单标记",
  reportingStation: "来源站", fusionId: "融合编号", timestamp: "融合时间", sendTime: "发送时间",
  speed: "速度", heading: "航向", altitudeM: "高度", latitude: "纬度", longitude: "经度",
  horizontalRangeM: "水平距离", distanceToDeviceM: "距设备距离", confidence: "置信度",
  sourceRadarTargets: "雷达目标", sourceOpticTargets: "光电目标",
  sourceRadioSignalEntitys: "无线电信号", sourceRadioPhotoTargetEntitys: "无线电测向目标",
  quality_meta: "质量信息", source_id: "信源编号", sensor_time_us: "传感器时间",
  gateway_recv_time_us: "网关接收时间", trust_level: "信任等级", verify_status: "核验状态",
  snr_db: "信噪比", signal_power: "信号功率", msg_version: "报文版本", remark: "备注",
  lon: "经度", lat: "纬度", alt_m: "高度", radial_speed_m_s: "径向速度",
  azimuth_deg: "方位角", elevation_deg: "俯仰角", slant_range_m: "斜距",
  vx_m_s: "X 方向速度", vy_m_s: "Y 方向速度", vz_m_s: "Z 方向速度", rcs: "雷达散射截面",
  ptz_azimuth_deg: "云台方位角", ptz_elevation_deg: "云台俯仰角",
  img_x0: "图像左边界", img_y0: "图像上边界", img_x1: "图像右边界", img_y1: "图像下边界",
  detect_confidence: "检测置信度", estimatedRange: "估计距离",
  thumbnail_jpeg: "JPEG 缩略图", visibleImage: "可见光图像", infraredImage: "红外图像",
  visibleWidth: "可见光宽度", visibleHeight: "可见光高度",
  infraredWidth: "红外宽度", infraredHeight: "红外高度", thermalSignature: "热特征",
  signal_id: "信号编号", center_freq_hz: "中心频率", bandwidth_hz: "带宽",
  power_dbm: "功率", doa_azimuth_deg: "测向方位角", doa_elevation_deg: "测向俯仰角",
  modulation_type: "调制类型", signal_label: "信号标签", duration_ms: "持续时间",
  Link_Type: "链路类型", recog_confidence: "识别置信度", target_model: "目标型号",
  remote_control: "遥控信息", video_transmission: "图传信息", protocolType: "协议类型",
  Sn: "序列号", Altitude: "海拔高度", Height: "相对高度", Yaw: "偏航角",
  VelNorth: "北向速度", VelEast: "东向速度", VelUp: "垂直速度",
  Factory: "厂商代码", Type: "类型代码", raw_payload: "原始载荷",
  plan_id: "计划编号", defense_center: "防御中心", zone_id: "防区编号",
  action_status: "行动状态", protected_zone: "防护区", mode: "模式", work_mode: "工作模式",
  hight: "高度", radius_Y: "黄色边界半径", radius_G: "绿色边界半径", radius_J: "警戒边界半径",
};

function fieldUnit(key) {
  if (key === "timestamp" || key === "sendTime") return "ms";
  if (["altitudeM", "horizontalRangeM", "distanceToDeviceM", "estimatedRange", "Altitude", "Height", "hight", "radius_Y", "radius_G", "radius_J"].includes(key)) return "m";
  if (["speed", "VelNorth", "VelEast", "VelUp"].includes(key)) return "m/s";
  if (["heading", "Yaw"].includes(key)) return "°";
  if (key === "power_dbm") return "dBm";
  if (key === "visibleWidth" || key === "visibleHeight" || key === "infraredWidth" || key === "infraredHeight") return "px";
  return key.endsWith("_m_s") ? "m/s" : key.endsWith("_deg") ? "°" :
    key.endsWith("_hz") ? "Hz" : key.endsWith("_db") ? "dB" :
    key.endsWith("_ms") ? "ms" : key.endsWith("_us") ? "μs" :
    key.endsWith("_m") ? "m" : "—";
}

function fieldTable(name, document) {
  const section = element("section", undefined, "field-section");
  section.append(element("h3", name));
  const table = element("table", undefined, "field-table");
  const head = element("thead");
  const header = element("tr");
  for (const label of ["中文字段名称", "原始字段名", "字段值", "单位"]) header.append(element("th", label));
  head.append(header);
  table.append(head);
  const body = element("tbody");
  function addRows(value, path, key) {
    if (value !== null && typeof value === "object" && Object.keys(value).length) {
      for (const [child, item] of Object.entries(value)) {
        addRows(item, Array.isArray(value) ? `${path}[${child}]` : (path ? `${path}.${child}` : child),
          Array.isArray(value) ? key : child);
      }
      return;
    }
    const row = element("tr");
    const valueCell = element("td");
    if (["raw_payload", "thumbnail_jpeg", "visibleImage", "infraredImage"].includes(key) && typeof value === "string") {
      const blob = element("details");
      const bytes = Math.floor(value.length * 3 / 4) - (value.match(/=*$/)[0].length);
      blob.append(element("summary", `Base64 · 约 ${bytes} 字节`), element("pre", value));
      valueCell.append(blob);
    } else {
      valueCell.textContent = value === null ? "空值" : typeof value === "object" ? JSON.stringify(value) : String(value);
    }
    row.append(element("td", fieldNames[key] || (/^Status_[1-8]$/.test(key) ? "状态 " + key.slice(7) : "未收录")),
      element("td", path), valueCell,
      element("td", fieldUnit(key)));
    body.append(row);
  }
  addRows(document, "", "");
  table.append(body);
  section.append(table);
  return section;
}

function renderAnswer(result, active, question = "") {
  const wrongCategory = question.includes("作战要素") &&
    !/融合输入|目标信息|原始输入/.test(question) &&
    result.fields?.["融合输入"] && !result.fields?.["当前作战要素"];
  const response = appendMessage(wrongCategory
    ? "这条历史回答返回了融合输入，与所问作战要素类别不一致。请重新提问以获取当前结果。"
    : result.text, "assistant");
  if (wrongCategory) {
    const oldAnswer = element("details", undefined, "source");
    oldAnswer.append(element("summary", "查看当时保存的原回答"), element("pre", result.text));
    response.append(oldAnswer);
  }
  if (!wrongCategory && result.fields && Object.keys(result.fields).length) {
    const tableDetails = element("details", undefined, "field-details");
    tableDetails.open = !result.summary_only;
    tableDetails.append(element("summary", "字段表"));
    for (const [name, document] of Object.entries(result.fields)) tableDetails.append(fieldTable(name, document));
    const jsonDetails = element("details", undefined, "field-details");
    jsonDetails.append(element("summary", "原始 JSON"), element("pre", JSON.stringify(result.fields, null, 2)));
    response.append(tableDetails, jsonDetails);
  }
  if (result.provenance?.fields.length) {
    const {fields, versions, queried_at, complete} = result.provenance;
    const details = element("details", undefined, "source");
    details.append(element("summary", "查询依据 · " + timeFormat.format(new Date(queried_at))),
      element("p", "字段 · " + fields.join("、")),
      element("p", result.status === "no_match" ? "本次查询没有匹配结果"
        : complete ? "已列出本次查询范围内的结果" : "部分数据缺失或仅展示最近记录"));
    if (versions.length) details.append(element("p", "归档版本 · " + versions.join("、")));
    response.append(details);
  }
  if (result.source) showSource(response, result.source);
  if (result.annotations) response.append(...result.annotations.map(annotationSummary));
  if (result.records?.length) showRecords(response, result.records);
  if (active) displayedDraft = (result.draft || result.preview)?.draft_id ?? null;
  if (result.draft || result.preview) showDraft(response, result.draft || result.preview, active);
  if (active && result.options) {
    const options = element("div", undefined, "record-options");
    result.options.forEach((record) => options.append(button(recordLabel(record),
      () => sendTurn({selected_record_id: record.record_id}, "选择 " + recordLabel(record)))));
    response.append(options);
  }
  return response;
}

const historyList = byId("history-list");

function hideHistory() {
  historyList.hidden = true;
  byId("history").setAttribute("aria-expanded", "false");
}

async function resumeConversation(id) {
  if (busy) return;
  setBusy(true);
  try {
    const data = await request("/v1/review/conversations/" + encodeURIComponent(id));
    hideHistory();
    conversation = id;
    displayedDraft = null;
    reviewNote.value = "";
    renderPending(data.pending);
    messages.replaceChildren();
    if (data.partial) appendMessage("升级前未保存的对话原文无法恢复。", "assistant");
    data.messages.forEach((message, i) => {
      const node = message.role === "user" ? appendMessage(message.text, "user")
        : renderAnswer(message, i === data.messages.length - 1, data.messages[i - 1]?.text);
      node.append(element("small", timeFormat.format(new Date(message.created_at)), "muted"));
    });
    await openRecord(data.page_record_id);
    messages.scrollTop = messages.scrollHeight;
    setBusy(false);
  } catch (error) {
    setBusy(false);
    statusLine.textContent = error.message;
  }
}

byId("history").addEventListener("click", async () => {
  if (!historyList.hidden && historyList.children.length) return hideHistory();
  setBusy(true);
  try {
    const {conversations} = await request("/v1/review/conversations");
    historyList.replaceChildren(...conversations.map(row => {
      const label = row.updated_at
        ? timeFormat.format(new Date(row.updated_at)) + " · " + row.preview.slice(0, 60)
        : "旧会话 · 未保存原文 · " + row.conversation_id.slice(0, 8);
      return button(label, () => resumeConversation(row.conversation_id));
    }));
    if (!conversations.length) historyList.append(element("p", "暂无历史对话。"));
    historyList.hidden = false;
    byId("history").setAttribute("aria-expanded", "true");
    setBusy(false);
  } catch (error) {
    setBusy(false);
    statusLine.textContent = error.message;
  }
});

async function sendTurn(data, description) {
  if (!ready || busy) return false;
  hideHistory();
  setBusy(true);
  try {
    const result = await request("/v1/review/chat", {
      conversation_id: conversation, page_record_id: selected, confirm_draft_id: displayedDraft, ...data,
    });
    conversation = result.conversation_id;
    renderPending(result.pending);
    appendMessage(description, "user");
    document.querySelectorAll(".record-options button, .confirm-review").forEach((option) => { option.disabled = true; });
    renderAnswer(result, true, description);
    if (result.review) {
      await refreshRecords();
      if (selected === result.review.record_id) await openRecord(selected);
    }
    messages.scrollTop = messages.scrollHeight;
    setBusy(false);
    return true;
  } catch (error) {
    setBusy(false);
    statusLine.textContent = error.message;
    return false;
  }
}

byId("composer").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = promptBox.value.trim();
  if (text && await sendTurn({message: text}, text)) {
    if (promptBox.value.trim() === text) promptBox.value = "";
    promptBox.focus();
  }
});

promptBox.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    byId("composer").requestSubmit();
  }
});

byId("statistics").addEventListener("click", () => sendTurn({message: "复核统计"}, "全局复核统计"));
byId("global-mode").addEventListener("click", () => openRecord(null));
byId("new-chat").addEventListener("click", () => {
  hideHistory();
  conversation = null;
  displayedDraft = null;
  renderPending(null);
  messages.replaceChildren();
  appendMessage("选中记录后可问「该目标的径向速度是多少？」；也可以查询评估记录、等级或理由，或输入复核建议。", "assistant");
  promptBox.value = "";
  statusLine.textContent = "";
  promptBox.focus();
});

refreshRecords().then(() => {
  ready = true;
  setBusy(false);
}).catch((error) => {
  byId("record-list").replaceChildren(element("p", error.message, "error"));
});
