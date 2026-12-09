"use strict";

const $ = (id) => document.getElementById(id);
const state = { history: [], jobs: [], dimensions: {}, run: null, runId: "", row: "",
                view: "overview", model: null, cases: [], watched: "", returnToRun: false,
                connections: [], activeConnection: "", canRemember: false, catalogRevision: 0,
                categories: {}, caseSource: "built-in" };
const pages = { overview: "评测概览", badcases: "缺陷报告", compare: "版本对比", alignment: "人评对照" };
const verdictLabels = { pass: "通过", partial: "部分通过", fail: "不通过", review: "待确认" };
const requestedRun = new URLSearchParams(location.search).get("run");
let renderedJobs = "";
let alignmentRequest = 0;
const profiles = {
  "chat-frames": ["https://api.openai.com/v1", "发送带时间戳的截图。音画同步项保留待复审。"],
  "chat-video": ["https://dashscope.aliyuncs.com/compatible-mode/v1", "接口须支持 video_url 和 Base64 视频。"],
  gemini: ["https://generativelanguage.googleapis.com/v1beta", "发送原生视频，由支持音画输入的 Gemini 裁判。"],
  "codex-cli": ["", "复用本机 Codex 登录。评测时向 Codex 发送带时间戳的截图，音画同步留待复审。"],
};

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

async function api(path, method = "GET", value) {
  const init = { method };
  if (method !== "GET") {
    const json = method === "POST";
    init.headers = { "X-VLM-Workspace": "1", "Content-Type": json ? "application/json" : "video/mp4" };
    init.body = json ? JSON.stringify(value) : value;
  }
  const response = await fetch(path, init);
  const content = response.headers.get("content-type") || "";
  const body = content.includes("application/json") ? await response.json() : await response.text();
  if (!response.ok) throw new Error(body.error || String(body));
  return body;
}

function notice(message) {
  $("notice").hidden = !message;
  $("notice").textContent = message || "";
}

function download(name, text, type) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = el("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function setView(view) {
  state.view = view;
  $("breadcrumb").textContent = pages[view];
  for (const key of Object.keys(pages)) $(key + "-panel").hidden = view !== key;
  document.querySelectorAll(".nav-button").forEach((button) => {
    const active = button.dataset.view === view;
    button.classList.toggle("selected", active);
    button.setAttribute("aria-current", active ? "page" : "false");
  });
  if (view === "badcases") showBadcases();
  if (view === "alignment") showAlignment();
}

function displayName(name) {
  return { "synthetic-baseline": "离线示例 · 基线", "synthetic-candidate": "离线示例 · 候选" }[name] || name;
}

function renderHistory() {
  $("history-count").textContent = state.history.length;
  const items = state.history.map((run) => {
    const name = run.review_of ? "复判 · " + run.judge : displayName(run.label);
    const button = el("button", name, run.id === state.runId ? "selected" : "");
    button.title = run.judge;
    button.addEventListener("click", () => loadRun(run.id)
      .then(() => setView(state.view === "alignment" ? "alignment" : "overview"))
      .catch((e) => notice(e.message)));
    return button;
  });
  if (!items.length) items.push(el("span", "暂无评测记录", "history-empty"));
  $("history").replaceChildren(...items);
  for (const id of ["baseline", "candidate"]) {
    const select = $(id);
    const previous = select.value;
    const rated = state.history.filter((run) => run.evaluated !== false && !run.review_of);
    const options = rated.map((run) => new Option(displayName(run.label), run.id));
    select.replaceChildren(new Option("选择评测记录", ""), ...options);
    const defaultBaseline = state.runId.startsWith("challenge-vlm-") ? "challenge-vlm-baseline" :
      state.runId.startsWith("challenge-") ? "challenge-baseline" : "demo-baseline";
    select.value = rated.some((run) => run.id === previous) ? previous
      : id === "baseline" ? (rated.find((run) => run.id === defaultBaseline)?.id || "")
        : (rated.find((run) => run.id === state.runId)?.id || "");
  }
}

function renderJobs(connected) {
  const running = state.jobs.filter((job) => job.status === "running");
  $("job-panel").hidden = connected && !running.length;
  $("job-connection").hidden = connected;
  const snapshot = JSON.stringify(running);
  if (snapshot === renderedJobs) return;
  renderedJobs = snapshot;
  $("job-list").replaceChildren(...running.map((job) => {
    const generating = job.stage === "generating" || job.phase?.startsWith("生成 MP4");
    const evaluating = job.stage === "evaluating" || job.phase === "评测 MP4";
    const stage = generating ? "正在生成" : evaluating ? "正在评测" : "正在运行";
    const caseId = job.case_id || (generating ? job.phase?.split(" · ")[1] : "");
    const row = el("div", null, "job-row");
    const head = el("div", null, "job-head");
    head.append(el("strong", stage));
    if (job.total > 0) head.append(el("span", `已处理 ${job.done} / ${job.total} 条`, "job-count"));
    const detail = el("p", [displayName(job.label), caseId].filter(Boolean).join(" · "), "job-meta");
    const bar = el("progress", null, "job-bar");
    bar.setAttribute("aria-label", stage + " · " + detail.textContent);
    if (job.total > 0) {
      bar.max = job.total;
      bar.value = job.done;
    }
    row.append(head, detail, bar);
    return row;
  }));
}

async function refresh() {
  let next;
  try {
    next = await api("/api/state");
  } catch {
    renderJobs(false);
    return false;
  }
  Object.assign(state, next);
  renderJobs(true);
  if ($("run-category").options.length === 1 && Object.keys(state.categories).length > 1) {
    $("run-category").replaceChildren(...Object.entries(state.categories).map(([id, name]) =>
      new Option(name, id)));
  }
  if (!state.runId && !state.watched && state.jobs.some((job) => job.id === requestedRun)) {
    state.watched = requestedRun;
  }
  const job = state.jobs.find((item) => item.id === state.watched);
  if (job?.status === "error") {
    notice("任务失败 · " + job.error);
    state.watched = "";
  } else if (!job && state.watched && state.history.some((run) => run.id === state.watched)) {
    const finished = state.watched;
    state.watched = "";
    await loadRun(finished);
    setView("overview");
  } else if (!state.runId && state.history.length) {
    await loadRun(state.history.find((item) => item.id === requestedRun)?.id || state.history[0].id);
  }
  renderHistory();
  return true;
}

function itemFlag(row) {
  if (row.status === "error") return ["处理失败", "error"];
  if (row.status === "ready") return ["已生成 MP4", "ready"];
  const values = Object.values(row.scores);
  if (state.run?.question_settings && values.some((item) => item.checks?.some((check) => check.verdict === "fail"))) {
    return ["确认缺陷", "bad"];
  }
  if (values.some((item) => item.score != null && item.score <= 2)) return ["低分缺陷", "bad"];
  if (values.some((item) => item.critical_failure)) return ["关键失败", "bad"];
  if (values.some((item) => item.status === "review")) return ["待复审", "review"];
  return ["已评分", "scored"];
}

function showMetrics() {
  const rows = state.run?.rows || [];
  const successful = rows.filter((row) => row.status === "ok");
  const values = [
    ["用例总数", rows.length],
    ["已评分用例", successful.filter((row) => Object.values(row.scores).some((item) => item.score != null)).length],
    ["缺陷用例", successful.filter((row) => itemFlag(row)[1] === "bad").length],
    ["待复审用例", successful.filter((row) => Object.values(row.scores).some((item) => item.status === "review")).length],
  ];
  $("metrics").replaceChildren(...values.map(([label, value]) => {
    const item = el("div", null, "metric");
    item.append(el("span", label), el("strong", state.run ? String(value).padStart(2, "0") : "—"));
    return item;
  }));
}

async function loadRun(id) {
  const run = await api("/api/runs/" + id);
  state.run = run;
  state.runId = id;
  const failed = run.rows.filter((row) => row.status === "error");
  if (failed.length && failed.length === run.rows.length) {
    const generatedNothing = run.generation_source && !run.rows.some((row) => row.video_ready);
    const reasons = [...new Set(failed.map((row) => row.error).filter(Boolean))];
    notice((generatedNothing ? "未生成 MP4" : "全部用例处理失败") +
      (reasons.length === 1 ? " · " + reasons[0] : "。可在用例详情查看原因。"));
  } else if (run.evaluation_error) {
    notice("MP4 已保存。评测未完成 · " + run.evaluation_error);
  } else {
    notice("");
  }
  state.row = (run.rows.find((row) => itemFlag(row)[1] === "bad") || run.rows[0])?.case.case_id || "";
  const styles = [...new Set(run.rows.map((row) => state.categories[row.case.category || "general"]))]
    .filter(Boolean).join(" / ");
  $("run-caption").textContent = [displayName(run.generator), styles, run.judge].filter(Boolean).join(" · ");
  $("case-filter").value = "all";
  showMetrics();
  showRows();
  showDetail();
  showBadcases();
  renderHistory();
}

function selectRow(id) {
  state.row = id;
  showRows();
  showDetail();
}

function showRows() {
  const rows = state.run?.rows || [];
  const filter = $("case-filter").value;
  const filtered = rows.filter((row) => filter === "all" ||
    (filter === "review" && row.status === "ok" && Object.values(row.scores).some((item) => item.status === "review")) ||
    itemFlag(row)[1] === filter);
  $("table-empty").hidden = Boolean(filtered.length);
  $("load-demo").hidden = Boolean(state.run);
  $("table-subtitle").textContent = filtered.length + " 条用例";
  $("case-rows").replaceChildren(...filtered.map((row) => {
    const id = row.case.case_id;
    const tr = el("tr", null, id === state.row ? "selected" : "");
    const main = el("td");
    const button = el("button", id);
    if (id === state.row) button.setAttribute("aria-current", "true");
    main.append(button);
    tr.addEventListener("click", () => selectRow(id));
    const grade = row.scores?.[row.case.focus]?.score;
    const flag = el("td");
    const [label, className] = itemFlag(row);
    flag.append(el("span", label, "flag " + className));
    tr.append(main, el("td", state.dimensions[row.case.focus] || row.case.focus),
              el("td", grade == null ? "—" : grade + " / 5"), flag);
    return tr;
  }));
}

function showDetail() {
  const panel = $("detail");
  const row = state.run?.rows.find((record) => record.case.case_id === state.row);
  const title = el("div", null, "panel-head");
  const heading = el("div");
  heading.append(el("h2", "证据预览"), el("p", row ? row.case.case_id : "请选择一条用例"));
  title.append(heading);
  panel.replaceChildren(title);
  if (!row || (row.status === "error" && !row.video_ready)) {
    panel.append(el("p", row?.error || "运行评测后可查看视频和时间戳。", "detail-placeholder"));
    if (row?.generation_task_id) panel.append(el("p", "万相任务 ID " + row.generation_task_id, "detail-placeholder"));
    return;
  }
  const video = el("video");
  video.controls = true;
  video.playsInline = true;
  video.preload = "metadata";
  video.src = "/api/runs/" + state.runId + "/video/" + row.case.case_id;
  const details = el("div", null, "score-list");
  function showSpan(evidence) {
    const line = el("div", null, "evidence");
    const seek = el("button", Number(evidence.start_s).toFixed(2) + "s", "timestamp");
    seek.setAttribute("aria-label", "跳到 " + evidence.start_s + " 秒");
    seek.addEventListener("click", () => {
      const jump = () => { video.currentTime = evidence.start_s; };
      if (video.readyState) jump();
      else video.addEventListener("loadedmetadata", jump, { once: true });
    });
    line.append(seek, el("span", evidence.observation));
    return line;
  }
  const prompt = el("details");
  prompt.append(el("summary", "生成提示词"), el("p", row.case.prompt || ""));
  prompt.append(el("p", row.case.check || ""));
  details.append(prompt);
  if (row.recheck?.protocol) details.append(questionTrace(row.recheck, showSpan));
  for (const [key, item] of Object.entries(row.scores || {})) {
    const entry = el("details");
    entry.open = key === row.case.focus;
    const label = el("summary", state.dimensions[key] || key);
    const score = item.score == null ? (item.status === "review" ? "待复审" : "不适用") : item.score + " / 5";
    label.append(el("b", score));
    entry.append(label);
    if (item.checks) {
      const coverage = "已判定权重 " + item.coverage.rated + "/" + item.coverage.total;
      entry.append(el("p", coverage + (item.critical_failure ? " · 关键判据失败" : "")));
      for (const check of item.checks) {
        const card = el("article", null, "criterion");
        const head = el("div", null, "criterion-head");
        const flags = "权重 " + check.weight + (check.critical ? " · 关键项" : "");
        head.append(el("strong", verdictLabels[check.verdict]), el("small", flags));
        card.append(head, el("p", check.check), el("p", check.reason), ...check.evidence.map(showSpan));
        entry.append(card);
      }
    } else {
      entry.append(el("p", item.reason), ...item.evidence.map(showSpan));
    }
    details.append(entry);
  }
  const save = el("a", "下载 MP4 ↓", "video-download");
  save.href = video.src;
  save.download = row.case.case_id + ".mp4";
  panel.append(video, save);
  const failed = row.error || state.run.evaluation_error;
  if (failed) panel.append(el("p", failed, "detail-placeholder"));
  panel.append(reviewPanel(state.runId, state.run, row, video));
  panel.append(details);
}

function questionTrace(trace, showSpan) {
  const details = el("details");
  const stages = { initial: "首判", second: "第二轮", third: "第三轮", describe: "描述观察", text_judge: "文本判定" };
  const answers = { pass: "是", fail: "否", review: "证据不足" };
  details.append(el("summary", "抽帧与问答记录"));
  for (const step of trace.rounds) {
    const model = step.actual_model || step.model;
    const frames = step.sampling?.frames || [];
    const sampling = frames.length ? frames.length + " 张截图" :
      step.sampling?.mode === "native_video" ? "原生视频" : "";
    details.append(el("p", [stages[step.stage], model, sampling, step.error].filter(Boolean).join(" · ")));
    for (const frame of frames.filter((item) => item.kind === "变化点")) {
      details.append(showSpan({ start_s: frame.s, observation: "重点采样 · 画面变化" }));
    }
  }
  for (const [key, votes] of Object.entries(trace.questions)) {
    if (votes.length > 1) {
      details.append(el("p", key + " · " + votes.map((vote) => answers[vote.verdict]).join(" / ")));
      for (const vote of votes) {
        details.append(...vote.evidence.map(showSpan));
      }
    }
  }
  if (trace.description_error) details.append(el("p", "观察描述失败 · " + trace.description_error));
  for (const span of trace.description) details.append(showSpan(span));
  return details;
}

function reviewSelect(values, placeholder) {
  const select = el("select");
  select.append(new Option(placeholder, ""), ...Object.entries(values)
    .map(([value, name]) => new Option(name, value)));
  return select;
}

function humanReviewForm(url, row, video) {
  const disclosure = el("details", null, "human-review");
  const form = el("form", null, "stack");
  const status = el("p", "正在读取人工标注…", "field-note");
  status.setAttribute("role", "status");
  const verdict = reviewSelect(verdictLabels, "未判定");
  const overall = el("label", "整条视频");
  overall.append(verdict);
  const scoreOptions = { 1: "1 / 5", 2: "2 / 5", 3: "3 / 5", 4: "4 / 5", 5: "5 / 5" };
  const scoreSelects = {};
  const scores = el("div", null, "human-scores");
  for (const [key, title] of Object.entries(state.dimensions)) {
    const modelScore = row.scores?.[key]?.score;
    const label = el("label");
    label.append(el("span", title), el("small", modelScore == null ? "裁判未打分" : "裁判 " + modelScore + " / 5"));
    const select = reviewSelect(scoreOptions, "人工未评分");
    scoreSelects[key] = select;
    label.append(select);
    scores.append(label);
  }
  const checks = el("details", null, "human-checks");
  checks.append(el("summary", "逐条标注专项判据"));
  const checkSelects = {};
  const rules = new Map((row.case.criteria || []).map((rule) => [rule.id, rule]));
  for (const item of Object.values(row.scores || {})) {
    for (const rule of item.checks || []) rules.set(rule.id, rule);
  }
  for (const rule of rules.values()) {
    const label = el("label", rule.check);
    if (rule.verdict) label.append(el("small", "裁判 · " + verdictLabels[rule.verdict], "field-note"));
    const select = reviewSelect(verdictLabels, "未判定");
    checkSelects[rule.id] = select;
    label.append(select);
    checks.append(label);
  }
  const noteLabel = el("label", "证据或修正备注");
  const note = el("textarea");
  note.maxLength = 2000;
  note.rows = 2;
  note.placeholder = "例如 2 秒时先出现了星星，期望先出现月牙";
  noteLabel.append(note);
  const timestamp = el("button", "记录当前播放时间", "outline compact");
  timestamp.type = "button";
  const timeLabel = el("span", "未记录时间", "field-note");
  const timeControls = el("div", null, "review-time");
  timeControls.append(timestamp, timeLabel);
  let evidenceTime = null;
  function setTime(seconds) {
    evidenceTime = seconds;
    timeLabel.textContent = seconds == null ? "未记录时间" : seconds.toFixed(2) + "s";
  }
  timestamp.addEventListener("click", () => {
    if (video.readyState) setTime(video.currentTime);
  });
  const save = el("button", "保存人工标注", "outline compact");
  save.disabled = true;
  let record;
  form.append(overall, scores);
  if (Object.keys(checkSelects).length) form.append(checks);
  form.append(noteLabel, timeControls, save, status);
  disclosure.append(el("summary", "人工判定与评分"), form);

  api(url).then((result) => {
    record = result;
    verdict.value = result.verdict;
    note.value = result.note;
    for (const [key, select] of Object.entries(scoreSelects)) select.value = result.scores[key] ?? "";
    for (const [key, select] of Object.entries(checkSelects)) select.value = result.checks[key] ?? "";
    setTime(result.evidence_s);
    status.textContent = result.revision ? "已保存人工标注" : "";
    save.disabled = false;
  }).catch((error) => { status.textContent = error.message; });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!record || save.disabled) return;
    save.disabled = true;
    const values = (selects, convert) => Object.fromEntries(Object.entries(selects)
      .filter(([, select]) => select.value).map(([key, select]) => [key, convert(select.value)]));
    try {
      record = await api(url, "POST", { fingerprint: record.fingerprint, revision: record.revision,
        verdict: verdict.value, scores: values(scoreSelects, Number), checks: values(checkSelects, String),
        note: note.value, evidence_s: evidenceTime });
      status.textContent = "已保存人工标注";
    } catch (error) { status.textContent = error.message; }
    finally { save.disabled = false; }
  });
  return disclosure;
}

function reviewPanel(runId, run, row, video) {
  const panel = el("section", null, "review-panel");
  const caseId = row.case.case_id;
  const base = "/api/runs/" + runId;
  panel.append(humanReviewForm(base + "/human-review/" + caseId, row, video));
  const modelPanel = el("div", null, "model-review");
  const caption = el("label", "换模型复判这条视频");
  const select = el("select");
  select.append(new Option("读取已保存裁判…", ""));
  caption.append(select);
  const start = el("button", "运行模型复判", "outline compact");
  start.disabled = true;
  const status = el("p", "", "field-note");
  status.setAttribute("role", "status");
  modelPanel.append(caption, start, status);
  panel.append(modelPanel);
  if (run.review_of) {
    const original = el("button", "查看上次评测 · " + run.review_of.judge, "text-button");
    original.addEventListener("click", () => loadRun(run.review_of.id).then(() => selectRow(run.review_of.case_id))
      .catch((error) => notice(error.message)));
    panel.append(original);
  }
  async function loadProfiles() {
    try {
      const { profiles } = await api("/api/connections");
      const available = profiles.filter((profile) => !profile.key_required);
      select.replaceChildren(new Option("选择已保存裁判", ""), ...available.map((profile) =>
        new Option(profile.model + " · " + (profile.base_url ? new URL(profile.base_url).host : "Codex CLI"), profile.id)));
      status.textContent = "";
      if (!available.length) {
        const connect = el("button", "连接裁判模型", "text-button");
        connect.addEventListener("click", () => {
          $("model-dialog").addEventListener("close", loadProfiles, { once: true });
          openModel();
        });
        status.replaceChildren(connect);
      }
    } catch (error) { status.textContent = error.message; }
  }
  loadProfiles();
  select.addEventListener("change", () => { start.disabled = !select.value; });
  start.addEventListener("click", async () => {
    if (!select.value || start.disabled) return;
    start.disabled = select.disabled = true;
    try {
      const { id } = await api(base + "/model-review/" + caseId, "POST", { profile_id: select.value });
      state.watched = id;
      status.textContent = "已提交复判";
      await refresh();
    } catch (error) { status.textContent = error.message; }
    finally { start.disabled = select.disabled = false; }
  });
  return panel;
}

async function showAlignment() {
  const request = ++alignmentRequest;
  const status = $("alignment-status");
  const results = $("alignment-results");
  results.replaceChildren();
  if (!state.runId) {
    status.textContent = "请选择一条评测记录。";
    return;
  }
  status.textContent = "正在按视频与提示词匹配 Benchmark 记录…";
  try {
    const data = await api("/api/runs/" + state.runId + "/benchmark");
    if (request !== alignmentRequest) return;
    status.textContent = data.database_available
      ? `已匹配 ${data.matched} / ${data.cases.length} 条成片。主站评分与单条人评为 1–5 分，Benchmark 机器分和成对偏好为 0–1。`
      : "还没有配置可读取的 Benchmark 数据库。";
    for (const item of data.cases) {
      const card = el("article", null, "alignment-card");
      card.append(el("h2", item.case_id));
      if (item.video_changed) card.append(el("p", "视频内容已变更，历史机器分已隐藏。", "field-note"));
      const primary = Object.entries(state.dimensions).map(([id, name]) => {
        const machine = item.machine[id];
        const human = item.human[id];
        return machine != null || human != null ? `${name} ${machine ?? "—"} / ${human ?? "—"}` : null;
      }).filter(Boolean);
      card.append(el("p", primary.length ? "主站机器分 / 人评分 · " + primary.join(" · ") : "主站暂无可显示的分数。",
                     "field-note"));
      if (!item.benchmark.length) card.append(el("p", "Benchmark 暂无同一成片和提示词的记录。", "field-note"));
      for (const match of item.benchmark) {
        const group = el("section", null, "alignment-match");
        const machine = match.scores.filter((score) => score.score != null)
          .map((score) => score.dimension + " " + score.score).join(" · ");
        group.append(el("h3", match.model + " · " + match.dimension),
          el("p", machine ? "机器分 · " + machine : "机器分待复审或未运行。", "field-note"),
          el("p", `单条人评 ${match.single.mean ?? "—"}（${match.single.n} 条） · 成对偏好 ${match.pair.mean ?? "—"}（${match.pair.n} 票）`,
             "field-note"));
        card.append(group);
      }
      results.append(card);
    }
  } catch (error) {
    if (request === alignmentRequest) status.textContent = error.message;
  }
}

function showBadcases() {
  const groups = new Map();
  $("download-report").disabled = !state.run;
  for (const row of state.run?.rows || []) {
    if (row.status !== "ok") continue;
    for (const [key, item] of Object.entries(row.scores)) {
      let findings = [];
      if (state.run.question_settings && item.checks) {
        const grouped = new Map();
        for (const check of item.checks.filter((check) => check.verdict === "fail")) {
          const previous = grouped.get(check.tag);
          grouped.set(check.tag, { ...item, reason: previous ? previous.reason + "；" + check.reason : check.reason,
            evidence: [...(previous?.evidence || []), ...check.evidence] });
        }
        findings = [...grouped];
      } else if (item.score != null && item.score <= 2) {
        findings = (item.tags.length ? item.tags : ["unclassified"]).map((tag) => [tag, item]);
      } else if (item.critical_failure) {
        findings = item.checks.filter((check) => check.critical && check.verdict === "fail")
          .map((check) => [check.tag, { ...item, reason: check.reason, evidence: check.evidence }]);
      }
      for (const [tag, finding] of new Map(findings)) {
        const name = (state.dimensions[key] || key) + " / " + tag;
        if (!groups.has(name)) groups.set(name, []);
        groups.get(name).push([row.case.case_id, finding]);
      }
    }
  }
  const panels = [...groups].sort((a, b) => b[1].length - a[1].length).map(([name, items]) => {
    const group = el("article", null, "group");
    const head = el("div", null, "panel-head");
    head.append(el("h2", name), el("span", items.length + " 条"));
    const list = el("ul");
    for (const [id, item] of items) {
      const entry = el("li");
      const button = el("button", id);
      button.addEventListener("click", () => { setView("overview"); $("case-filter").value = "all"; selectRow(id); });
      const grade = item.score == null ? "维度待复审" : item.score + " / 5";
      entry.append(button, el("span", " · " + grade + " · " + item.reason));
      if (item.evidence.length) {
        entry.append(el("small", item.evidence.map((e) => e.start_s + "–" + e.end_s + "s " + e.observation).join("；")));
      }
      list.append(entry);
    }
    group.append(head, list);
    return group;
  });
  $("badcases").replaceChildren(...(panels.length ? panels : [el("p", "当前评测没有低分缺陷。", "empty")]));
}

function modelHint() {
  const mode = $("provider").value;
  const codex = mode === "codex-cli";
  $("base-url").placeholder = profiles[mode][0];
  $("base-field").hidden = codex;
  $("key-field").hidden = codex;
  $("remember-option").hidden = codex || !state.canRemember;
  $("endpoint-models").textContent = codex ? "获取 Codex 账户模型" : "获取此端点的模型";
  $("model-hint").textContent = profiles[mode][1];
  $("audio-option").hidden = mode !== "chat-video";
  $("model-feedback").hidden = true;
}

function activateProfile(profile) {
  state.model = profile ? { ...profile, profile_id: profile.id } : null;
  $("model-button-text").textContent = profile?.model || "连接模型";
  $("model-button-text").title = profile?.key_required ? "已保存，待填写 API Key" : profile?.model || "";
  $("model-indicator").classList.toggle("filled", Boolean(profile && !profile.key_required));
}

function setConnections(data) {
  state.connections = data.profiles;
  state.activeConnection = data.active;
  state.canRemember = data.can_remember;
  const active = state.connections.find((profile) => profile.id === state.activeConnection);
  activateProfile(active);
  $("remember-option").hidden = !state.canRemember;
  $("connection-select").replaceChildren(new Option(
    state.connections.length ? "新建 API 连接" : "暂无已保存连接", ""
  ), ...state.connections.map((profile) => (
    new Option(profile.model + " · " + (profile.base_url ? new URL(profile.base_url).host : "Codex CLI"),
               profile.id)
  )));
  $("connection-select").value = active?.id || "";
  for (const [id, placeholder] of [["question-reviewer", "沿用首判模型"],
    ["question-interpreter", "由视觉裁判直接判断"]]) {
    const select = $(id);
    const old = select.value;
    const options = state.connections.filter((profile) => !profile.key_required &&
      (id !== "question-reviewer" || profile.id !== active?.id));
    select.replaceChildren(new Option(placeholder, ""), ...options.map((profile) =>
      new Option(profile.model + " · " + (profile.base_url ? new URL(profile.base_url).host : "Codex CLI"), profile.id)));
    if (options.some((profile) => profile.id === old)) select.value = old;
  }
}

function resetCatalog() {
  state.catalogRevision += 1;
  $("catalog-option").hidden = true;
  $("model-catalog").replaceChildren();
  $("catalog-status").textContent = "";
}

function fillProfile(profile) {
  $("connection-select").value = profile?.id || "";
  $("provider").value = profile?.provider || "chat-frames";
  $("base-url").value = profile?.base_url || "";
  $("model-id").value = profile?.model || "";
  $("api-key").value = "";
  $("api-key").placeholder = profile?.has_key ? "留空沿用此端点的已保存凭据" : "输入此端点的 API Key";
  $("remember-key").checked = profile?.remember || false;
  $("send-audio").checked = profile?.audio || false;
  $("recheck").checked = profile?.recheck ?? true;
  $("connection-status").textContent = !profile ? "可先查询端点支持的模型，也可直接填模型 ID。"
    : profile.key_required ? "连接已保存。请补填 API Key 后再验证或评分。"
    : profile.verified ? "已保存 · 视觉输入验证通过" : "连接已保存。可验证此模型的视觉输入。";
  resetCatalog();
  modelHint();
}

async function discover() {
  $("rescan").disabled = true;
  $("discover-results").textContent = "正在检查模型服务、Codex CLI、DSH 和下载目录…";
  try {
    const { services, codex, downloaded, dsh_installed: dshInstalled } = await api("/api/machine-models");
    const apiButtons = services.flatMap((server) => server.models.map((model) => {
      const button = el("button", server.label + " · " + model, "detected");
      button.type = "button";
      button.addEventListener("click", () => {
        fillProfile(null);
        $("base-url").value = server.base_url;
        $("model-id").value = model;
        modelHint();
        $("model-id").focus();
      });
      return button;
    }));
    const codexButtons = codex.models.map((model) => {
      const button = el("button", model.name + (model.default ? " · 账户默认" : ""), "detected");
      button.type = "button";
      button.addEventListener("click", () => {
        fillProfile(null);
        $("provider").value = "codex-cli";
        $("model-id").value = model.id;
        modelHint();
        $("save-model").focus();
      });
      return button;
    });
    const catalogMessages = {
      missing: "未找到 Codex CLI。",
      signed_out: "已找到 Codex CLI，当前没有可用登录。",
      unavailable: codex.detail || "Codex 模型目录暂不可用。",
      ready: "该账户目录暂未列出支持图像输入的模型。",
    };
    const dshEndpoint = services.find((server) => server.base_url === "http://127.0.0.1:3080/v1");
    const dshItems = [];
    if (dshInstalled) {
      dshItems.push(el("h3", "DeepSeek Harness · 已安装", "inventory-label"));
      dshItems.push(el("p", dshEndpoint?.models.length
        ? "3080 端口有可查询的兼容模型，见运行中的模型服务。"
        : "3080 端口未返回兼容模型清单。DSH 的应用内登录与评测工作台的连接分开管理。"));
      const direct = el("button", "配置 DeepSeek 官方 API · 抽帧", "detected");
      direct.type = "button";
      direct.addEventListener("click", () => {
        const existing = state.connections.find((profile) => profile.provider === "chat-frames" &&
          profile.base_url === "https://api.deepseek.com" && profile.model === "deepseek-flash");
        fillProfile(existing || null);
        if (!existing) {
          $("base-url").value = "https://api.deepseek.com";
          $("model-id").value = "deepseek-flash";
          $("connection-status").textContent = "请填写 DeepSeek API Key，然后验证视觉输入。";
        }
        $(existing?.has_key ? "verify-model" : "api-key").focus();
      });
      dshItems.push(direct);
    }
    $("local-summary").textContent = "扫描这台电脑 · " + (apiButtons.length + codexButtons.length) + " 个可选";
    $("discover-results").replaceChildren(
      el("h3", "Codex CLI · 使用现有登录", "inventory-label"),
      ...(codexButtons.length ? codexButtons : [el("p", catalogMessages[codex.status])]),
      ...dshItems,
      el("h3", "运行中的模型服务", "inventory-label"),
      ...(apiButtons.length ? apiButtons : [el("p", "默认本机端口没有返回模型。")]),
      el("h3", "已下载的模型", "inventory-label"),
      ...(downloaded.length ? downloaded.map((item) => el("span", item.runtime + " · " + item.name,
        "downloaded-model")) : [el("p", "常用下载目录未发现 Ollama 或 LM Studio 模型。")]),
    );
  } catch (error) {
    $("discover-results").textContent = error.message;
  } finally {
    $("rescan").disabled = false;
  }
}

function openModel(continueRun = false) {
  state.returnToRun = continueRun;
  if (!$("model-dialog").open) {
    fillProfile(state.connections.find((profile) => profile.id === state.activeConnection));
    $("local-inventory").open = !state.activeConnection;
    $("model-dialog").showModal();
  }
  discover();
}

function updateCases(cases, source = "built-in") {
  if (!Array.isArray(cases) || cases.some((item) => !item || typeof item.case_id !== "string" ||
      typeof item.prompt !== "string" || typeof item.check !== "string")) throw new Error("用例 JSON 格式无效");
  state.cases = cases;
  state.caseSource = source;
  if (source === "import") {
    const styles = [...new Set(cases.map((item) => item.category || "general"))];
    if (styles.length === 1 && state.categories[styles[0]]) $("run-category").value = styles[0];
  }
  $("cases-label").textContent = "查看 " + cases.length + " 条用例";
  $("case-preview").replaceChildren(...cases.slice(0, 24).map((item) => {
    const node = el("div", null, "case-line");
    node.append(el("b", item.case_id), el("span", item.prompt), el("p", item.check));
    return node;
  }));
  const selected = new Set(selectedGenerationCases().map((item) => item.case_id));
  const choices = cases.slice(0, 24);
  const keepSelection = choices.some((item) => selected.has(item.case_id));
  $("generation-case-list").replaceChildren(...choices.map((item, index) => {
    const label = el("label", null, "tick");
    const input = el("input");
    input.type = "checkbox";
    input.value = item.case_id;
    input.checked = keepSelection ? selected.has(item.case_id) : index === 0;
    label.append(input, document.createTextNode(item.case_id));
    return label;
  }));
  updateVideoOptions();
  updateUploads();
}

async function loadBuiltinCases() {
  const category = $("run-category").value;
  const cases = await api("/api/cases?category=" + encodeURIComponent(category));
  if ($("run-category").value === category) updateCases(cases);
}

function matchedFiles() {
  const files = new Map();
  for (const file of $("videos").files) {
    if (/\.mp4$/i.test(file.name)) files.set(file.name.replace(/\.mp4$/i, ""), file);
  }
  return state.cases.filter((item) => files.has(item.case_id)).map((item) => [item, files.get(item.case_id)]);
}

function selectedGenerationCases() {
  const ids = new Set([...$("generation-case-list").querySelectorAll("input:checked")].map((input) => input.value));
  return state.cases.filter((item) => ids.has(item.case_id));
}

function updateVideoOptions() {
  const mode = $("video-source").value;
  const local = mode === "local";
  const upload = mode === "upload";
  const custom = mode === "custom";
  const autoScore = $("auto-score").checked;
  $("local-video-hint").hidden = !local;
  $("generator-version").hidden = !(upload || custom);
  $("generator").required = upload || custom;
  $("generator").placeholder = custom ? "填写服务接受的模型 ID" : "例如 generator-v2";
  $("upload-option").hidden = !upload;
  $("category-option").hidden = local;
  $("case-options").hidden = local;
  $("wan-options").hidden = $("wan-options").disabled = mode !== "wan";
  $("custom-video-options").hidden = $("custom-video-options").disabled = !custom;
  $("codex-animation-options").hidden = mode !== "codex-animation";
  $("generation-cases").hidden = local || upload;
  $("auto-score-option").hidden = upload;
  $("question-options").hidden = local || (!upload && !autoScore);
  $("question-models").hidden = !$("question-mode").checked;
  $("selected-model-label").textContent = local ? "月球邮局 · 卡通风" :
    (state.model && !state.model.key_required ? "裁判 · " + state.model.model : "尚未连接裁判模型");
  $("start-run").textContent = upload ? "开始评分" : autoScore ? "生成 MP4 并评分" : "生成 MP4";
  $("generation-count").textContent = "已选 " + selectedGenerationCases().length + " 条用例。" +
    (mode === "wan" ? "万相按视频生成计费。" : "");
}

function updateUploads() {
  $("run-feedback").textContent = $("video-source").value === "upload" && $("videos").files.length
    ? "已匹配 " + matchedFiles().length + " / " + $("videos").files.length + " 个文件名"
    : "";
}

async function openRun() {
  if ($("video-source").value !== "local" && !state.cases.length) await loadBuiltinCases();
  updateVideoOptions();
  if (!$("run-dialog").open) $("run-dialog").showModal();
}

function needJudge() {
  if (state.model && !state.model.key_required) return false;
  $("run-dialog").close();
  openModel(true);
  return true;
}

async function loadDemo() {
  $("load-demo").disabled = true;
  try {
    const result = await api("/api/demo", "POST", {});
    state.watched = result.id;
    notice("");
    await refresh();
  } catch (error) {
    notice(error.message);
  } finally {
    $("load-demo").disabled = false;
  }
}

document.querySelectorAll("[data-view]").forEach((item) => item.addEventListener("click", () => setView(item.dataset.view)));
$("refresh-alignment").addEventListener("click", showAlignment);
document.querySelectorAll("[data-close]").forEach((item) => item.addEventListener("click", () => $(item.dataset.close).close()));
$("case-filter").addEventListener("change", showRows);
$("load-demo").addEventListener("click", loadDemo);
$("new-run").addEventListener("click", () => openRun().catch((e) => notice(e.message)));
$("open-model").addEventListener("click", () => openModel());
$("provider").addEventListener("change", () => {
  if (Object.values(profiles).some(([url]) => url === $("base-url").value)) $("base-url").value = "";
  resetCatalog();
  modelHint();
});
$("base-url").addEventListener("input", resetCatalog);
$("api-key").addEventListener("input", resetCatalog);
$("connection-select").addEventListener("change", () =>
  fillProfile(state.connections.find((profile) => profile.id === $("connection-select").value)));
$("new-connection").addEventListener("click", () => { fillProfile(null); $("base-url").focus(); });
$("rescan").addEventListener("click", discover);
function modelSettings() {
  return { provider: $("provider").value, base_url: $("base-url").value.trim(),
    model: $("model-id").value.trim(), api_key: $("api-key").value.trim(),
    audio: $("send-audio").checked, recheck: $("recheck").checked,
    profile_id: $("connection-select").value, remember: $("remember-key").checked };
}
$("endpoint-models").addEventListener("click", async () => {
  if (!$("base-url").reportValidity()) return;
  resetCatalog();
  const revision = state.catalogRevision;
  $("endpoint-models").disabled = true;
  $("catalog-status").textContent = "正在查询此端点可用模型…";
  try {
    const models = await api("/api/endpoint-models", "POST", modelSettings());
    if (revision !== state.catalogRevision) return;
    $("catalog-status").textContent = models.length
      ? "端点返回 " + models.length + " 个模型。视觉能力可单独验证。"
      : "端点未列出可用模型，可手填模型 ID。";
    if (models.length) {
      $("model-catalog").replaceChildren(new Option("选择模型", ""), ...models.map((model) =>
        new Option(model.name === model.id ? model.id : model.name + " · " + model.id, model.id)));
      $("catalog-option").hidden = false;
    }
  } catch (error) {
    if (revision === state.catalogRevision) $("catalog-status").textContent = error.message;
  } finally { $("endpoint-models").disabled = false; }
});
$("model-catalog").addEventListener("change", () => {
  if ($("model-catalog").value) $("model-id").value = $("model-catalog").value;
});
$("verify-model").addEventListener("click", async () => {
  if (!$("model-form").reportValidity()) return;
  const feedback = $("model-feedback");
  feedback.hidden = false;
  feedback.textContent = "正在用合成画面验证视觉输入…";
  $("verify-model").disabled = true;
  try {
    const result = await api("/api/verify-model", "POST", { model: modelSettings() });
    feedback.textContent = "视觉输入验证通过 · " + result.model;
  } catch (error) { feedback.textContent = error.message; }
  finally { $("verify-model").disabled = false; }
});
$("model-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("save-model").disabled = true;
  try {
    setConnections(await api("/api/connections", "POST", modelSettings()));
    $("api-key").value = "";
    if (state.returnToRun && state.model?.key_required) {
      fillProfile(state.model);
      return;
    }
    $("model-dialog").close();
    if (state.returnToRun) await openRun();
  } catch (error) {
    $("model-feedback").hidden = false;
    $("model-feedback").textContent = error.message;
  } finally { $("save-model").disabled = false; }
});
$("default-cases").addEventListener("click", async () => {
  try { await loadBuiltinCases(); }
  catch (error) { $("run-feedback").textContent = error.message; }
});
$("run-category").addEventListener("change", async () => {
  if (state.caseSource !== "built-in") {
    $("run-feedback").textContent = "本次评测使用新的画风分类。已选用例的提示词继续保留。";
    return;
  }
  try { await loadBuiltinCases(); }
  catch (error) { $("run-feedback").textContent = error.message; }
});
$("download-cases").addEventListener("click", () =>
  download("cases.json", JSON.stringify(state.cases, null, 2), "application/json"));
$("import-cases").addEventListener("change", async (event) => {
  try {
    const [file] = event.target.files;
    if (file) updateCases(JSON.parse((await file.text()).replace(/^\uFEFF/, "")), "import");
  } catch (error) { $("run-feedback").textContent = error.message; }
});
$("videos").addEventListener("change", updateUploads);
$("video-source").addEventListener("change", async () => {
  updateVideoOptions();
  updateUploads();
  if ($("video-source").value !== "local" && !state.cases.length) {
    try { await loadBuiltinCases(); }
    catch (error) { $("run-feedback").textContent = error.message; }
  }
});
$("auto-score").addEventListener("change", updateVideoOptions);
$("question-mode").addEventListener("change", updateVideoOptions);
$("generation-case-list").addEventListener("change", updateVideoOptions);
$("generate").addEventListener("click", async () => {
  const topic = $("topic").value.trim();
  if (!topic) { $("topic").focus(); return; }
  if (needJudge()) return;
  $("generate").disabled = true;
  $("start-run").disabled = true;
  $("run-feedback").textContent = "正在生成测试用例…";
  try {
    updateCases(await api("/api/generate", "POST", {
      topic, count: Number($("case-count").value), model: state.model, category: $("run-category").value,
    }), "model");
    $("run-feedback").textContent = "已生成 " + state.cases.length + " 条用例。";
  } catch (error) { $("run-feedback").textContent = error.message; }
  finally { $("generate").disabled = false; $("start-run").disabled = false; }
});
$("run-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const source = $("video-source").value;
  const autoScore = $("auto-score").checked;
  const autoGenerate = source !== "upload" && source !== "local";
  const cases = autoGenerate ? selectedGenerationCases() : [];
  const matched = source === "upload" ? matchedFiles() : [];
  if (autoGenerate && !cases.length) { $("run-feedback").textContent = "请选择至少一条用例。"; return; }
  if (source === "upload" && !matched.length) {
    $("run-feedback").textContent = "请上传至少一个文件名与用例匹配的 MP4。";
    return;
  }
  if ((source === "upload" || (autoGenerate && autoScore)) && needJudge()) return;
  $("start-run").disabled = true;
  $("generate").disabled = true;
  try {
    const category = $("run-category").value;
    const questionPipeline = $("question-mode").checked ? {
      reviewer: $("question-reviewer").value, interpreter: $("question-interpreter").value,
      all_votes: $("question-all-votes").checked,
    } : undefined;
    if (source === "upload") {
      const { id } = await api("/api/prepare", "POST", {
        cases: matched.map(([item]) => item), generator: $("generator").value, category,
      });
      for (const [item, file] of matched) {
        $("run-feedback").textContent = "正在上传 " + file.name + "…";
        await api("/api/upload/" + id + "/" + item.case_id, "PUT", file);
      }
      await api("/api/start", "POST", { id, model: state.model, question_pipeline: questionPipeline });
      state.watched = id;
    } else {
      let videoSettings;
      if (source === "wan") {
        videoSettings = { base_url: $("wan-url").value.trim(), api_key: $("wan-key").value.trim(),
          duration: Number($("wan-duration").value) };
      } else if (source === "custom") {
        videoSettings = { url: $("custom-video-url").value.trim(), api_key: $("custom-video-key").value.trim(),
          download_origin: $("custom-download-origin").value.trim() };
      }
      const { id } = await api("/api/generate-videos", "POST", { source, cases, category, generator: $("generator").value,
        animation_model: $("codex-animation-model").value.trim(),
        video_settings: videoSettings, auto_score: autoScore, model: state.model, question_pipeline: questionPipeline });
      $("wan-key").value = "";
      $("custom-video-key").value = "";
      state.watched = id;
    }
    $("run-dialog").close();
    setView("overview");
    notice("");
    await refresh();
  } catch (error) { $("run-feedback").textContent = error.message; }
  finally { $("start-run").disabled = false; $("generate").disabled = false; }
});
$("download-report").addEventListener("click", async () => {
  try { download("badcases.md", await api("/api/runs/" + state.runId + "/report"), "text/markdown"); }
  catch (error) { notice(error.message); }
});

function renderComparison(data) {
  const article = el("article", null, "comparison");
  const summary = el("div", null, "comparison-summary");
  summary.append(el("strong", String(data.count).padStart(2, "0")), el("span", "项分数回归"));
  article.append(summary);
  let table;
  let list;
  const text = (line) => line.replace(/&(?:amp|lt|gt|quot|#124|#x27);/g, (entity) =>
    ({ "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#124;": "|", "&#x27;": "'" })[entity]);
  for (const line of data.report.split("\n")) {
    if (!line || line.startsWith("# ")) continue;
    if (line.startsWith("| ")) {
      if (/^\|[\s|:\-]+$/.test(line)) continue;
      const head = !table;
      if (head) {
        table = el("table");
        const scroll = el("div", null, "table-scroll");
        scroll.append(table);
        article.append(scroll);
      }
      const row = el("tr");
      row.append(...line.split("|").slice(1, -1).map((cell) => el(head ? "th" : "td", text(cell.trim()))));
      table.append(row);
    } else if (line.startsWith("## ")) {
      table = null;
      list = null;
      article.append(el("h2", text(line.slice(3))));
    } else if (line.startsWith("- ")) {
      if (!list) { list = el("ul"); article.append(list); }
      list.append(el("li", text(line.slice(2))));
    } else {
      article.append(el("p", text(line)));
    }
  }
  return article;
}

$("compare-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const names = new URLSearchParams({ baseline: $("baseline").value, candidate: $("candidate").value });
  $("download-comparison").hidden = true;
  $("comparison").replaceChildren(el("p", "正在比较…", "empty"));
  try {
    const data = await api("/api/compare?" + names);
    $("comparison").replaceChildren(renderComparison(data));
    $("download-comparison").hidden = false;
    $("download-comparison").onclick = () => download("regression.md", data.report, "text/markdown");
  } catch (error) { $("comparison").replaceChildren(el("p", error.message, "notice")); }
});

modelHint();
showMetrics();
showRows();
showDetail();
api("/api/connections").then(setConnections).catch((error) => notice(error.message));
refresh().then((updated) => {
  if (updated && !state.history.length && !state.jobs.length) loadDemo();
}).catch((e) => notice(e.message));
setInterval(() => refresh().catch((e) => notice(e.message)), 2500);
