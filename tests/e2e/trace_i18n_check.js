// 查看器日语界面：jsdom 离线打开 tools/trace_view.html，fetch 全部是假的（不起服务、不调模型）。
//   node trace_i18n_check.js <trace_view.html>
// 1. 字典：ja 覆盖 zh 的全部键、没有空值、模板参数 {名字} 两边一致
// 2. ?lang=ja 打开（地址参数优先并写回 localStorage 的 ui_lang）：渲染运行列表、新建运行、
//    几次假运行（waiting / done / error / 待确认 / 交给 Muse / 轮到人，带会议步骤「发言」「追问」），逐个点流程图节点、
//    打开运行配置、点各个按钮出提示；再用离线模式打开一份出错的记录。
//    扫描所有文字节点和 title / aria-label / placeholder 等属性：字典里出现过的中文界面文字一条都不能留下
//    （假数据里的内容先剔掉：步骤名、卡名、模型结果、服务端错误这些本来就该原样显示）
// 3. 数据原样：步骤名、模型结果、服务端返回的错误在日语界面里照旧是中文
// 4. 切回中文：不刷新页面，选中的运行和节点不变，界面变回中文，没有日文假名；再切日语照样
// 每条检查打印一行「✓ …」，失败抛异常（退出码非 0）。
const fs = require("fs");
const assert = require("assert");
const { JSDOM } = require("jsdom");

const VIEW = process.argv[2];
const html = fs.readFileSync(VIEW, "utf8");
const ok = (msg) => console.log("  ✓", msg);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------- 假数据 ----------
const SCRIPT = [
  "角色清单 roster ENGINEER MEETING_CHAIR",
  "遍历 r 于 rounds",
  "  发言",
  "    角色 MEETING_CHAIR",
  "    任务 r.topic",
  "    记录 speech",
  "  追问",
  "    角色 ENGINEER",
  "    任务 speech",
  "    记录 ask",
  "  如果 ask.decide == 通过",
  "    跳转 fin 最大 2",
  "标记: fin",
  "存储 notes speech",
  "实现",
  "  角色 ENGINEER",
  "  任务 写代码",
  "  格式 implementation",
  "  记录 result",
  "审查",
  "  角色 REVIEWER_GPT",
  "  任务 result",
  "  格式 review",
  "  记录 rv",
  "成本合计 total roster",
].join("\n") + "\n";
const LINE = { roster: 1, each: 2, speak: 3, ask: 7, cond: 11, jump: 12, label: 13, store: 14, impl: 15, review: 20, cost: 25 };
const reviewSchema = {
  type: "object", required: ["decide", "summary", "issues"], additionalProperties: false,
  properties: {
    decide: { enum: ["通过", "需修改"] },
    summary: { type: "string", minLength: 1, description: "一句话结论（卡里写的说明）" },
    score: { type: "integer" },
    ok: { type: "boolean" },
    issues: { type: "array", minItems: 1, items: { type: "object", properties: { where: { type: "string" }, detail: { type: "string" } } } },
    tags: { type: "array", items: { type: "string" } },
    extra: {},
  },
};
const implSchema = {
  type: "object", required: ["status", "summary", "changes", "verification"],
  properties: { status: { enum: ["完成", "未完成"] }, summary: { type: "string" }, changes: { type: "array", items: { type: "string" } },
    verification: { type: "object", properties: { method: { type: "string" }, executed: { type: "boolean" }, result: { type: "string" } } } },
};
const planSchema = {
  type: "object", required: ["tasks"],
  properties: { summary: { type: "string" }, tasks: { type: "array", items: { type: "object", properties: { agent: { type: "string" }, content: { type: "string" } } } } },
};
const AGENTS = [
  { name: "ENGINEER", model: "cli:goose/glm-5.3", category: "实现", cost: 1, description: "写代码的卡（卡说明）" },
  { name: "MEETING_CHAIR", model: "human", category: "会议", cost: 0, description: "主持会议" },
  { name: "REVIEWER_GPT", model: "cli:test/gpt", cost: 2 },
];
function meetingEvents() {
  return [
    { type: "roster", line: LINE.roster, roles: ["ENGINEER", "MEETING_CHAIR"] },
    { type: "each", line: LINE.each, count: 2 },
    { type: "task", line: LINE.speak, seq: 1, step: 1, name: "发言", role: "MEETING_CHAIR", status: "ok", seconds: 12.5, model: "human",
      task: "议题：登录接口怎么拆", result: { summary: "各位先说说接口怎么分" }, item: { index: 1, total: 2 },
      confirm: [{ action: "submit", actor: "viewer:张三" }, { action: "approve", actor: "workflow_ctl~李四" }] },
    { type: "task", line: LINE.ask, seq: 2, step: 2, name: "追问", role: "ENGINEER", status: "ok", seconds: 75, model: "cli:goose/glm-5.3", via: "submit",
      task: "各位先说说接口怎么分", result: { decide: "需修改", summary: "缺少错误码", task: "补上错误码表" }, item: { index: 1, total: 2 }, cost: 1 },
    { type: "if", line: LINE.cond, seq: 3, value: false },
    { type: "task", line: LINE.speak, seq: 4, step: 3, name: "发言", role: "MEETING_CHAIR", status: "ok", seconds: 8, model: "human",
      task: "议题：错误码", result: { summary: "错误码表补上了" }, item: { index: 2, total: 2 }, source: "external", actor: "workflow_ctl" },
    { type: "task", line: LINE.ask, seq: 5, step: 4, name: "追问", role: "ENGINEER", status: "rejected", seconds: 30, model: "cli:goose/glm-5.3", via: "json",
      task: "错误码表补上了", result: { decide: "通过", summary: "可以了" }, reject: { text: "再看一遍边界情况" }, item: { index: 2, total: 2 }, usage: { total_usd: 0.012 } },
    { type: "if", line: LINE.cond, seq: 6, value: true },
    { type: "jump", line: LINE.jump, seq: 7, count: 1, item: { index: 2, total: 2 } },
    { type: "store", line: LINE.store, seq: 8, size: 3 },
  ];
}
// 离线打开：出错停下的运行（会议步骤 + 改代码失败）
const ERR_TRACE = {
  workflow: "meeting_demo", status: "error", error: "第 5 步失败：模型超时（服务端原文）", started: "2026-12-01T10:00:00+0800", finished: "2026-12-01T11:12:00+0800",
  script: SCRIPT, inputs: { goal: "做一个登录接口" }, cost_spent: 3, usd_spent: 0.12, resumes: 1,
  _formats: { implementation: implSchema, review: reviewSchema },
  _control: { mode: "step", stop_roles: ["ENGINEER"], confirm_before: ["ENGINEER"], confirm_after: ["审查"], max_attempts: 3,
    models: { ENGINEER: "cli:goose/glm-5.3" }, roles: { REVIEWER_GPT: "REVIEWER_X" },
    history: [{ at: "2026-12-01T10:00:00", op: "configure", max_attempts: 3 }] },
  events: meetingEvents().concat([
    { type: "task", line: LINE.impl, seq: 9, step: 5, name: "实现", role: "ENGINEER", default_role: "ENGINEER_LITE", model_override: "cli:x/y",
      status: "error", error: "模型超时：连接被重置", raw: "坏掉的回复", seconds: 900, agentic: true, model: "cli:x/y", task: "写代码" },
    { type: "task", line: LINE.impl, seq: 10, step: 5, name: "实现", role: "ENGINEER", status: "ok", seconds: 300, model: "cli:goose/glm-5.3",
      task: "写代码", result: { status: "完成", summary: "登录接口写完了", changes: ["api/login.zs"], verification: { method: "跑测试", executed: true, result: "12 个用例通过" } } },
    { type: "task", line: LINE.impl, seq: 11, step: 5, name: "实现", role: "ENGINEER", status: "aborted", seconds: 3, task: "写代码" },
    { type: "cost", line: LINE.cost, seq: 12, total: 3, budget: 2, status: "超出" },
  ]),
};
const STALE_TRACE = Object.assign({}, ERR_TRACE, { status: "running", error: null, finished: null, _alive: false, _control: null, pid: 4321,
  events: meetingEvents().concat([{ type: "task", line: LINE.impl, seq: 9, step: 5, name: "实现", role: "ENGINEER", status: "running", started: "2026-12-01T10:30:00+0800", agentic: true, task: "写代码" }]) });

function liveTrace(name, extra) {
  return Object.assign({
    _name: name, workflow: "meeting_demo", status: "waiting", updated: "1", started: "2026-12-01T10:00:00+0800",
    script: SCRIPT, inputs: { goal: "做一个登录接口" }, cost_spent: 2, _agents: AGENTS, _formats: { implementation: implSchema, review: reviewSchema },
    _control: { mode: "auto", stop_roles: [], confirm_before: ["审查"], confirm_after: ["实现"], max_attempts: 4, models: {}, roles: {}, history: [] },
    events: meetingEvents(),
  }, extra);
}
const RUNS = {
  "wait.json": liveTrace("wait.json", {
    pending: { phase: "before", line: LINE.review, step: 6, name: "审查", role: "REVIEWER_GPT", card: "REVIEWER_GPT", model: "cli:test/gpt", agentic: true,
      format: "review", schema: reviewSchema, prompt: "请审查下面的代码（提示词原文）", system: "你是审查员（卡的系统提示）", last_error: "上次超时（服务端原文）", card_error: "卡文件坏了（服务端原文）" },
    events: meetingEvents().concat([
      { type: "task", line: LINE.impl, seq: 9, step: 5, name: "实现", role: "ENGINEER", status: "ok", seconds: 30, model: "cli:goose/glm-5.3", task: "写代码",
        result: { status: "未完成", summary: "还差测试", changes: [], verification: { method: "跑测试", executed: false } } },
      { type: "task", line: LINE.review, seq: 10, step: 6, name: "审查", role: "REVIEWER_GPT", status: "waiting", task: "看看实现" },
    ]),
  }),
  "muse.json": liveTrace("muse.json", {
    pending: { phase: "before", reason: "muse", line: LINE.impl, step: 5, name: "实现", role: "ENGINEER", card: "ENGINEER", format: "implementation",
      schema: implSchema, cwd: "/work/demo", test_cmd: "bash test.sh" },
    _muse: { status: "running", job: "job-7", claimed_at: "2026-12-01T10:20:00+0800" },
    events: meetingEvents().concat([{ type: "task", line: LINE.impl, seq: 9, step: 5, name: "实现", role: "ENGINEER", status: "waiting", task: "写代码" }]),
  }),
  "human.json": liveTrace("human.json", {
    pending: { phase: "before", reason: "human", line: LINE.speak, step: 1, name: "发言", role: "MEETING_CHAIR", card: "MEETING_CHAIR", item: { index: 1, total: 2 } },
    events: [{ type: "roster", line: LINE.roster, roles: ["ENGINEER"] }, { type: "each", line: LINE.each, count: 2 },
      { type: "task", line: LINE.speak, seq: 1, step: 1, name: "发言", role: "MEETING_CHAIR", status: "waiting", task: "议题：登录接口怎么拆", item: { index: 1, total: 2 } }],
  }),
  "review.json": liveTrace("review.json", {
    pending: { phase: "after", line: LINE.impl, step: 5, name: "实现", role: "ENGINEER", attempt: 2, max_attempts: 2, schema: planSchema,
      result: { summary: "分了两项", tasks: [{ agent: "ENGINEER", content: "写登录接口" }, { agent: "MEETING_CHAIR", content: "开会定错误码" }] },
      notes: [{ attempt: 1, text: "第一次意见：拆细一点" }], item: { index: 1, total: 1 },
      plan: { path: "tasks", agent_field: "agent", content_field: "content", roster: ["ENGINEER", "MEETING_CHAIR"], budget: 5, nodes: ["实现"], record: "plan" } },
    events: meetingEvents().concat([{ type: "task", line: LINE.impl, seq: 9, step: 5, name: "实现", role: "ENGINEER", status: "review", attempt: 2, seconds: 20,
      task: "写代码", result: { summary: "分了两项" } }]),
  }),
  "after.json": liveTrace("after.json", {
    pending: { phase: "after", line: LINE.review, step: 6, name: "审查", role: "REVIEWER_GPT", attempt: 1, max_attempts: 3, schema: reviewSchema,
      result: { decide: "通过", summary: "整体可以", issues: [{ where: "login.zs", detail: "命名" }] } },
    events: meetingEvents().concat([{ type: "task", line: LINE.review, seq: 9, step: 6, name: "审查", role: "REVIEWER_GPT", status: "review", attempt: 1, task: "看看实现",
      result: { decide: "通过", summary: "整体可以" } }]),
  }),
  "run.json": liveTrace("run.json", { status: "running", _alive: true, _control: { mode: "auto", stop_roles: [], max_attempts: 4, models: {}, roles: {}, history: [], handoff: true },
    events: meetingEvents().concat([{ type: "task", line: LINE.impl, seq: 9, step: 5, name: "实现", role: "ENGINEER", status: "running", started: "2026-12-01T10:30:00+0800", agentic: true, task: "写代码" }]) }),
  "done.json": liveTrace("done.json", { status: "done", finished: "2026-12-01T10:30:00+0800", seconds: 1800, _control: null }),
  "abort.json": liveTrace("abort.json", { status: "aborted", _control: { mode: "step", stop_roles: [], max_attempts: 4, models: {}, roles: {}, history: [{ at: "2026-12-01T10:05:00", op: "abort" }] } }),
  "gone.json": liveTrace("gone.json", { status: "running", _alive: false, pid: 999,
    events: meetingEvents().concat([{ type: "task", line: LINE.impl, seq: 9, step: 5, name: "实现", role: "ENGINEER", status: "running", started: "2026-12-01T10:30:00+0800", task: "写代码" }]) }),
};
const RUN_LIST = [
  { name: "wait.json", workflow: "meeting_demo", status: "waiting", waiting_step: 6, controlled: true, calls: 5, errors: 1, current: { step: 6, name: "审查", role: "REVIEWER_GPT" },
    started: "2026-12-01T10:00:00+0800", cost_spent: 2, usd_spent: 0.5, goal: "做一个登录接口" },
  { name: "muse.json", workflow: "meeting_demo", status: "waiting", waiting_reason: "muse", muse: { status: "queued" }, waiting_step: 5, calls: 4, started: "2026-12-01T10:00:00+0800" },
  { name: "museFail.json", workflow: "meeting_demo", status: "waiting", waiting_reason: "muse", muse: { status: "failed" }, waiting_step: 5, calls: 4 },
  { name: "museDone.json", workflow: "meeting_demo", status: "waiting", waiting_reason: "muse", muse: { status: "done" }, waiting_step: 5, calls: 4 },
  { name: "museRun.json", workflow: "meeting_demo", status: "waiting", waiting_reason: "muse", muse: { status: "running" }, waiting_step: 5, calls: 4 },
  { name: "human.json", workflow: "meeting_demo", status: "waiting", waiting_reason: "human", waiting_step: 1, calls: 0 },
  { name: "review.json", workflow: "meeting_demo", status: "waiting", waiting_step: 5, calls: 5, controlled: true },
  { name: "after.json", workflow: "meeting_demo", status: "waiting", calls: 5 },
  { name: "run.json", workflow: "meeting_demo", status: "running", handoff: true, calls: 5, current: { step: 5, name: "实现", role: "ENGINEER" }, started: "2026-12-01T10:00:00+0800" },
  { name: "gone.json", workflow: "other_flow", status: "running", alive: false, calls: 5, started: "2026-12-01T10:00:00+0800", updated: "2026-12-01T10:40:00+0800" },
  { name: "done.json", workflow: "other_flow", status: "done", calls: 9, started: "2026-12-01T08:00:00+0800", finished: "2026-12-01T10:30:00+0800", cost_spent: 7 },
  { name: "err.json", workflow: "other_flow", status: "error", error: "第 3 步：模型超时（服务端原文）", calls: 3, errors: 2, seconds: 125 },
  { name: "abort.json", workflow: "other_flow", status: "aborted", calls: 1 },
];
const PLAN = { record: "plan", editable: true, budget: 5, roster: [{ name: "ENGINEER", cost: 1 }, { name: "MEETING_CHAIR", cost: 0 }],
  rows: [
    { item: { agent: "ENGINEER", content: "写登录接口（清单内容）" }, state: "done", cost: 1, confirm_before: true, confirm_after: false },
    { item: { agent: "MEETING_CHAIR", content: "开会定错误码（清单内容）" }, state: "todo", cost: 0, control: { model: "cli:a/b" } },
    { item: { agent: "ENGINEER", content: "补测试（清单内容）" }, state: "held", cost: null },
    { item: { agent: "ENGINEER", content: "联调（清单内容）" }, state: "tried" },
    { item: { agent: "ENGINEER", content: "上线（清单内容）" }, state: "waiting" },
  ] };
const ENTRIES = { entries: [{ entry: "demo.zs", workflow: "meeting_demo", title: "会议演示入口（脚本标题）", nodes: ["发言", "实现"], roles: ["ENGINEER", "REVIEWER_GPT"] }], agents: AGENTS };
const SERVER_FIELD_ERR = "summary: 服务端字段错误（原文）";
const SERVER_ERR = "第 6 步对不上：现在停在第 7 步（服务端原文）";

// 假数据里出现的所有字符串（数据，本来就该原样显示）
function dataStrings() {
  const out = new Set();
  (function walk(v) {
    if (typeof v === "string") { out.add(v); return; }
    if (v && typeof v === "object") Object.keys(v).forEach((k) => { out.add(k); walk(v[k]); });
  })([ERR_TRACE, RUNS, RUN_LIST, PLAN, ENTRIES, SERVER_ERR, SERVER_FIELD_ERR]);
  SCRIPT.split("\n").forEach((l) => { out.add(l); out.add(l.trim()); });
  out.add("ask.decide = 通过");
  // 卡的中文显示名（ROLE_LABEL）和卡分类属于「角色名 / 卡名」，按任务约定原样显示
  const m = html.match(/var ROLE_LABEL = \{([\s\S]*?)\};/);
  (m ? m[1].match(/"[^"]*"/g) : []).forEach((s) => out.add(JSON.parse(s)));
  return Array.from(out).filter((s) => s.length >= 2).sort((a, b) => b.length - a.length);
}

// ---------- 页面 ----------
function openPage(url, opts = {}) {
  const errors = [], posts = [];
  let tick = null;
  const head = opts.live ? '<head><meta name="trace-live" content="1"><meta name="trace-write" content="1">' : "<head>";
  let page = html.replace("<head>", () => head);
  if (opts.sample) page = page.replace('<script type="application/json" id="sample-real">null</script>',
    () => '<script type="application/json" id="sample-real">' + JSON.stringify(opts.sample).replace(/<\//g, "<\\/") + "</script>");
  const dom = new JSDOM(page, {
    runScripts: "dangerously", url, pretendToBeVisual: true,
    beforeParse(w) {
      if (opts.storage) Object.keys(opts.storage).forEach((k) => w.localStorage.setItem(k, opts.storage[k]));
      w.addEventListener("error", (e) => errors.push(String(e.message || e.error)));
      w.scrollTo = () => {};   // jsdom 没实现；页面切运行时会调
      w.confirm = w.alert = () => { errors.push("不应调用浏览器弹窗"); };
      if (!opts.live) return;
      const realTimeout = w.setTimeout.bind(w);
      // 轮询的 1.5 秒定时器换成手动触发；别的定时器（复制按钮恢复文字等）照常
      w.setTimeout = (cb, ms) => { if (ms === 1500) { tick = cb; return 1; } return realTimeout(cb, ms); };
      w.fetch = async (url, o = {}) => {
        let data, status = 200;
        const u = String(url);
        if (o.method === "POST") {
          posts.push({ url: u, body: JSON.parse(o.body) });
          status = 400; data = { ok: false, error: SERVER_ERR, errors: [SERVER_FIELD_ERR] };
        } else if (u === "api/whoami") data = { name: "张三" };
        else if (u === "api/runs") data = { dir: "/work/runs", runs: RUN_LIST };
        else if (u === "api/entries") data = ENTRIES;
        else if (u.startsWith("api/plan?")) {
          if (u.includes("wait.json")) data = PLAN; else { status = 400; data = { error: "没有清单" }; }
        } else if (u.startsWith("api/run?")) {
          const name = decodeURIComponent(u.split("name=")[1]);
          data = JSON.parse(JSON.stringify(RUNS[name] || {}));
        } else { status = 404; data = {}; }
        return { ok: status === 200, status, json: async () => data };
      };
    },
  });
  const w = dom.window, d = w.document;
  const P = {
    w, d, errors, posts,
    async settle(ms = 40) { await sleep(ms); },
    async poll() { if (tick) { const t = tick; tick = null; t(); } await sleep(40); },
    async go(hash) { w.location.hash = hash; await sleep(60); await P.poll(); },
    click(el, what) { assert(el, "找不到：" + what); el.dispatchEvent(new w.MouseEvent("click", { bubbles: true })); },
    // 页面上能被人看到或读屏读到的文字：文字节点（含 SVG、隐藏块）+ 属性 + 标题
    texts() {
      const out = [d.title, d.body.getAttribute("data-drop") || ""];
      const tw = d.createTreeWalker(d.documentElement, w.NodeFilter.SHOW_TEXT);
      let n;
      while ((n = tw.nextNode())) {
        const p = n.parentNode && n.parentNode.nodeName;
        if (p === "SCRIPT" || p === "STYLE" || p === "TITLE") continue;
        if (n.nodeValue.trim()) out.push(n.nodeValue);
      }
      d.querySelectorAll("[title],[aria-label],[placeholder],optgroup[label],[data-prefix]").forEach((el) => {
        ["title", "aria-label", "placeholder", "label", "data-prefix"].forEach((a) => { if (el.hasAttribute(a)) out.push(el.getAttribute(a)); });
      });
      return out.join("\n");
    },
    close() { w.close(); },
  };
  return P;
}

// ---------- 断言工具 ----------
let DICT = null, FRAGS = null, DATA = null, KEYRE = null;
// 中日写法本来就一样的键（不是漏译）。别的键 ja 和 zh 一模一样就算照抄中文
const SAME_OK = ["time.sec", "time.min", "st.aborted", "act.abort", "who.mcpName", "confirm.op", "detail.true", "detail.false", "code.end", "type.integer"];
// 中文字典里出现、日语译文里也照常用的同形词（「外部の判断待ち」的「判断」）
const SAME_WORDS = ["判断"];
function prepare(dict) {
  DICT = dict;
  // 只有中日同形的词（中止、成立、整数…）不算残留：它们在日语界面里本来就会出现
  const jaAll = SAME_OK.map((k) => dict.ja[k]).concat(SAME_WORDS).join("\n");
  const frags = new Map();   // 中文片段 -> 来自哪个键
  Object.keys(dict.zh).forEach((k) => {
    dict.zh[k].replace(/<[^>]+>/g, "\u0000").split(/\{\w+\}|\u0000/).forEach((f) => {
      f = f.trim();
      // 至少两个汉字才查（单字「是」「否」「卡」在数据里太常见）；日语译文里本来就有的（中止、成立、整数…）不算残留
      if ((f.match(/[一-鿿]/g) || []).length < 2 || jaAll.includes(f)) return;
      if (!frags.has(f)) frags.set(f, k);
    });
  });
  FRAGS = frags;
  DATA = dataStrings();
  const prefixes = Array.from(new Set(Object.keys(dict.zh).map((k) => k.split(".")[0])));
  KEYRE = new RegExp("\\b(" + prefixes.join("|") + ")\\.[a-zA-Z][\\w.]*\\b");
}
function stripData(text) {
  let t = text;
  DATA.forEach((s) => {
    if (!t.includes(s)) return;
    // 短的中文数据（「完成」「通过」这类结论值）只在前后不挨着汉字时才当数据剔掉，
    // 免得把界面文字里的同样几个字（「已完成」）也抠掉、漏报
    if (s.length <= 3 && /[一-鿿]/.test(s)) {
      const re = new RegExp("(?<![\\u4e00-\\u9fff])" + s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "(?![\\u4e00-\\u9fff])", "g");
      t = t.replace(re, "\u0001");
    } else t = t.split(s).join("\u0001");
  });
  return t;
}
function leaks(text) {
  const t = stripData(text), found = [];
  FRAGS.forEach((key, f) => { if (t.includes(f)) found.push(f + "（" + key + "）"); });
  return found;
}
const seen = [];   // 日语模式下扫过的所有文字，最后一起查
function scanJa(P, where) {
  const text = P.texts();
  seen.push(text);
  const bad = leaks(text);
  assert.deepStrictEqual(bad, [], where + "：日语界面里还有中文界面文字：\n  " + bad.join("\n  "));
  const raw = stripData(text).match(KEYRE);
  assert(!raw, where + "：界面上露出了字典键（字典里缺这个键？）：" + (raw && raw[0]));
  return text;
}
function clickAllNodes(P, where) {
  const lines = Array.from(P.d.querySelectorAll("#flow .node")).map((g) => g.getAttribute("data-line"));
  assert(lines.length >= 8, where + "：流程图节点太少（" + lines.length + "）");
  lines.forEach((ln) => {
    P.click(P.d.querySelector('#flow .node[data-line="' + ln + '"]'), "节点 " + ln);
    scanJa(P, where + " 节点 " + ln);
  });
  return lines.length;
}

(async () => {
  // ---------- 1. 字典 ----------
  {
    const P = openPage("file:///trace_view.html");
    await P.settle();
    const I = P.w.TRACE_I18N;
    assert(I && I.dict && I.dict.zh && I.dict.ja, "页面没有暴露 TRACE_I18N.dict");
    const zk = Object.keys(I.dict.zh), jk = Object.keys(I.dict.ja);
    const miss = zk.filter((k) => !(k in I.dict.ja)), extra = jk.filter((k) => !(k in I.dict.zh));
    assert.deepStrictEqual(miss, [], "ja 缺键：" + miss.join(", "));
    assert.deepStrictEqual(extra, [], "ja 多出 zh 没有的键：" + extra.join(", "));
    ok("字典：ja 覆盖 zh 的全部 " + zk.length + " 个键，没有多余的键");
    const empty = zk.filter((k) => typeof I.dict.ja[k] !== "string" || !I.dict.ja[k].trim() || typeof I.dict.zh[k] !== "string" || !I.dict.zh[k].trim());
    assert.deepStrictEqual(empty, [], "有空值：" + empty.join(", "));
    ok("字典：没有空值");
    const params = (s) => (s.match(/\{\w+\}/g) || []).sort().join(" ");
    const badP = zk.filter((k) => k !== "wait.museDone" && params(I.dict.zh[k]) !== params(I.dict.ja[k]));
    // wait.museDone：中文用不带分隔的 {at}，日语用带分隔的 {atDot}，两个参数都会传
    assert.deepStrictEqual(badP, [], "模板参数两边不一致：" + badP.join(", "));
    ok("字典：每条的模板参数 {…} 中日一致");
    const copied = zk.filter((k) => I.dict.ja[k] === I.dict.zh[k] && /[一-鿿]/.test(I.dict.zh[k]) && !SAME_OK.includes(k));
    assert.deepStrictEqual(copied, [], "ja 照抄了中文（真是同形词就加进 SAME_OK）：" + copied.join(", "));
    ok("字典：除了 " + SAME_OK.length + " 个中日同形的键（中止、成立、整数…），没有照抄中文的译文");
    const kana = zk.filter((k) => /[぀-ヿ]/.test(I.dict.zh[k]));
    assert.deepStrictEqual(kana, [], "中文字典里混进了假名：" + kana.join(", "));
    ok("字典：中文值里没有假名");
    assert.strictEqual(P.d.documentElement.lang, "zh-CN");
    assert.strictEqual(I.lang(), "zh");
    ok("默认语言是中文（没有 ?lang、localStorage 也没存）：<html lang=zh-CN>");
    prepare(I.dict);
    P.close();
  }

  // ---------- 2. 实时模式、日语 ----------
  const P = openPage("http://127.0.0.1:8765/?lang=ja", { live: true, storage: { ui_lang: "zh" } });
  await P.settle(80);
  const { d, w } = P;
  assert.strictEqual(d.documentElement.lang, "ja", "<html lang> 应该是 ja");
  assert.strictEqual(w.localStorage.getItem("ui_lang"), "ja", "地址里的 ?lang=ja 应该写回 localStorage");
  ok("?lang=ja 优先于 localStorage 里的 zh，并写回 ui_lang=ja；<html lang=ja>");
  assert(d.querySelectorAll("#runs-body tr.run-row").length === RUN_LIST.length, "运行列表行数不对");
  let t = scanJa(P, "运行列表");
  assert(t.includes("実行一覧") && t.includes("ログイン中：张三"), "列表页标题 / 当前用户没有译");
  assert(d.title.includes("ワークフロー実行ビューア"), "页面标题没有译：" + d.title);
  ok("运行列表（" + RUN_LIST.length + " 次运行，各种状态）：没有中文界面文字残留，页面标题是日语");
  // 筛选：每个选项都扫一遍（空列表文字也要译）
  for (const v of ["active", "running", "waiting", "done", "bad"]) {
    d.getElementById("runs-filter").value = v;
    d.getElementById("runs-filter").dispatchEvent(new w.Event("change", { bubbles: true }));
    scanJa(P, "运行列表筛选 " + v);
  }
  d.getElementById("runs-wf").value = "other_flow";
  d.getElementById("runs-wf").dispatchEvent(new w.Event("change", { bubbles: true }));
  d.getElementById("runs-filter").value = "waiting";
  d.getElementById("runs-filter").dispatchEvent(new w.Event("change", { bubbles: true }));
  t = scanJa(P, "运行列表空筛选");
  assert(t.includes("条件に一致する実行はありません"), "空筛选提示没有译");
  d.getElementById("runs-filter").value = ""; d.getElementById("runs-wf").value = "";
  d.getElementById("runs-filter").dispatchEvent(new w.Event("change", { bubbles: true }));
  ok("运行列表筛选（含没有结果时的提示）都是日语");

  // 新建运行
  P.click(d.getElementById("new-run"), "新建运行按钮");
  await P.settle(60);
  scanJa(P, "新建运行");
  const sp = d.getElementById("start-panel");
  sp.querySelector('[data-start-field="max_attempts"]').value = "99";
  P.click(sp.querySelector('[data-start="go"]'), "启动");
  t = scanJa(P, "新建运行：次数不对");
  assert(t.includes("最大試行回数は 1〜50 の整数で指定してください"), "尝试次数错误提示没有译");
  sp.querySelector('[data-start-field="max_attempts"]').value = "3";
  sp.querySelector('[data-start-rule="confirm_before"][value="发言"]').checked = true;
  P.click(sp.querySelector('[data-start="go"]'), "启动");
  scanJa(P, "新建运行：确认");
  P.click(sp.querySelector('[data-start="go-yes"]'), "确定启动");
  await P.settle(60);
  t = scanJa(P, "新建运行：服务端拒绝");
  assert(t.includes(SERVER_ERR), "服务端返回的错误应该原样显示");
  ok("新建运行面板：表单、校验提示、二次确认都是日语；服务端错误原样显示");
  // 新建运行面板开着时切中文再切回：已勾的规则留着
  P.click(d.querySelector('.lang-switch [data-lang="zh"]'), "中文");
  await P.settle(60);
  assert(d.getElementById("start-panel").textContent.includes("新建运行"), "切中文后新建运行面板没变回中文");
  assert(d.querySelector('#start-panel [data-start-rule="confirm_before"][value="发言"]').checked, "切语言后勾选的规则丢了");
  assert.strictEqual(d.querySelector('#start-panel [data-start-field="max_attempts"]').value, "3", "切语言后填的次数丢了");
  P.click(d.querySelector('.lang-switch [data-lang="ja"]'), "日本語");
  await P.settle(60);
  assert(d.querySelector('#start-panel [data-start-rule="confirm_before"][value="发言"]').checked, "切回日语后勾选的规则丢了");
  scanJa(P, "新建运行：切回日语");
  ok("新建运行面板填到一半切语言：勾选和次数都留着");
  P.click(d.querySelector('#start-panel [data-start="close"]'), "关闭");

  // 运行页：停在第 6 步（开始前）
  await P.go("#run=" + encodeURIComponent("wait.json"));
  assert(d.body.classList.contains("view-run"), "没进运行页");
  t = scanJa(P, "运行页 wait");
  assert(t.includes("发言") && t.includes("追问"), "会议步骤名（数据）应该原样显示");
  assert(d.getElementById("run-plan").textContent.includes("割り当て一覧"), "分配清单没有渲染或没有译");
  assert(d.getElementById("act"), "停住的节点应该有「自分で対応」表单");
  let n = clickAllNodes(P, "运行页 wait");
  ok("停在开始前的运行：概况、流程图、分配清单、" + n + " 个节点的详情都没有中文界面文字；步骤名「发言」「追问」原样");
  // 由我来做：表单校验、换卡执行、中止确认、服务端错误
  P.click(d.querySelector('#flow .node[data-line="' + LINE.review + '"]'), "审查节点");
  const act = () => d.getElementById("act");
  P.click(act().querySelector('[data-add]'), "添加一条");
  P.click(act().querySelector('[data-act="submit"]'), "提交结果");
  t = scanJa(P, "由我来做：页面校验");
  assert(t.includes("まだ提出できません"), "页面校验提示没有译");
  assert(/空にはできません|必須項目です|次のいずれかを選んでください/.test(t), "字段错误没有译");
  P.click(act().querySelector('[data-act="exec-as"]'), "按所选执行");
  scanJa(P, "由我来做：没选卡");
  P.click(act().querySelector('[data-mode="json"]'), "JSON");
  const ta = act().querySelector("#act-json");
  ta.value = "{ 坏的"; ta.dispatchEvent(new w.Event("input", { bubbles: true }));
  P.click(act().querySelector('[data-mode="form"]'), "表单");
  t = scanJa(P, "由我来做：JSON 写坏");
  assert(t.includes("JSON にエラーがあります"), "JSON 错误提示没有译");
  const ta2 = act().querySelector("#act-json");   // 切回表单失败后整块重画过，要重新取
  ta2.value = '{"decide":"通过","summary":"好","issues":[{"where":"a"}]}'; ta2.dispatchEvent(new w.Event("input", { bubbles: true }));
  P.click(act().querySelector('[data-act="submit"]'), "提交结果");
  await P.settle(60);
  t = scanJa(P, "由我来做：服务端拒绝");
  assert(t.includes("服务端字段错误（原文）"), "服务端字段错误应该原样显示");
  assert(P.posts.length >= 1 && P.posts[P.posts.length - 1].url === "api/submit", "应该 POST api/submit");
  P.click(act().querySelector('[data-act="abort"]'), "中止");
  t = scanJa(P, "由我来做：中止确认");
  assert(t.includes("この実行を中止しますか？"), "中止确认没有译");
  P.click(act().querySelector('[data-act="abort-no"]'), "不中止");
  ok("「自分で対応」：页面校验、JSON 错误、中止确认是日语；服务端字段错误原样显示");
  // 运行配置
  P.click(d.querySelector('[data-cfg="open"]'), "编辑配置");
  scanJa(P, "运行配置");
  const cfg = d.getElementById("run-config");
  cfg.querySelector('[data-cfg-field="max_attempts"]').value = "";
  P.click(cfg.querySelector('[data-cfg="save"]'), "保存配置");
  t = scanJa(P, "运行配置：清空次数");
  assert(t.includes("最大試行回数は空欄にできません"), "配置错误提示没有译");
  cfg.querySelector('[data-cfg-field="max_attempts"]').value = "7";
  cfg.querySelector('[data-cfg-rule="confirm_after"][value="追问"]').checked = true;
  ok("运行配置：编辑面板和错误提示是日语");
  // 切中文：不刷新，运行、节点、编辑中的配置都留着
  w.__noReload = 1;
  const selBefore = d.querySelector("#flow .node.sel").getAttribute("data-line");
  P.click(d.querySelector('.lang-switch [data-lang="zh"]'), "中文");
  await P.settle(80);
  assert.strictEqual(w.__noReload, 1, "切语言不应该刷新页面");
  assert.strictEqual(d.documentElement.lang, "zh-CN");
  assert.strictEqual(w.localStorage.getItem("ui_lang"), "zh");
  assert(w.location.search.includes("lang=zh"), "地址里的 ?lang= 应该跟着改成 zh：" + w.location.search);
  assert.strictEqual(w.location.hash, "#run=wait.json", "切语言后选中的运行变了");
  assert.strictEqual(d.querySelector("#flow .node.sel").getAttribute("data-line"), selBefore, "切语言后选中的节点变了");
  assert.strictEqual(d.querySelector('#run-config [data-cfg-field="max_attempts"]').value, "7", "编辑中的配置被冲掉了");
  assert(d.querySelector('#run-config [data-cfg-rule="confirm_after"][value="追问"]').checked, "编辑中的勾选被冲掉了");
  const zhText = P.texts();
  assert(zhText.includes("由我来做（扮演") && zhText.includes("流程结构 · workflow.wf，叠加本次运行") && zhText.includes("分配清单"), "切回中文后界面没有变回中文");
  const kana = zhText.match(/[぀-ヿ]+/g) || [];
  assert.deepStrictEqual(kana, [], "中文界面里还有日文假名：" + kana.slice(0, 5).join(" "));
  ok("切到中文：不刷新页面，?lang 和 ui_lang 改成 zh，选中的运行 / 节点 / 编辑中的配置都留着，界面没有假名");
  P.click(d.querySelector('.lang-switch [data-lang="ja"]'), "日本語");
  await P.settle(80);
  assert.strictEqual(d.documentElement.lang, "ja");
  assert.strictEqual(d.querySelector('#run-config [data-cfg-field="max_attempts"]').value, "7", "切回日语后编辑中的配置被冲掉了");
  scanJa(P, "切回日语");
  P.click(d.querySelector('#run-config [data-cfg="cancel"]'), "取消");
  ok("再切回日语：照样全是日语，编辑中的配置还在");

  // 其他几次运行
  for (const name of ["muse.json", "human.json", "review.json", "after.json", "run.json", "gone.json", "done.json", "abort.json"]) {
    await P.go("#run=" + encodeURIComponent(name));
    assert.strictEqual(d.getElementById("run-pick").value, name, "没切到 " + name);
    scanJa(P, "运行页 " + name);
    n = clickAllNodes(P, "运行页 " + name);
  }
  ok("交给 Muse / 轮到人 / 待确认（带分配清单）/ 运行中 / 进程没了 / 已完成 / 已中止的运行：每个节点的详情都没有中文界面文字");
  // 待确认：打回、改了再通过、到上限
  await P.go("#run=" + encodeURIComponent("after.json"));
  P.click(d.querySelector('#flow .node[data-line="' + LINE.review + '"]'), "审查节点");
  P.click(act().querySelector('[data-act="reject"]'), "打回");
  P.click(act().querySelector('[data-act="reject-yes"]'), "确定打回");
  t = scanJa(P, "待确认：打回没写意见");
  assert(t.includes("差し戻しの理由を入力してください"), "打回提示没有译");
  P.click(act().querySelector('[data-act="revise"]'), "改了再通过");
  scanJa(P, "待确认：改了再通过");
  P.click(act().querySelector('[data-act="approve"]'), "通过");
  await P.settle(60);
  t = scanJa(P, "待确认：服务端拒绝");
  // 有逐条字段错误时页面只取总错误冒号前那段当标题，下面逐条列出（中文模式也是这样）
  assert(t.includes(SERVER_FIELD_ERR), "服务端字段错误应该原样显示");
  assert.strictEqual(act().querySelector('[data-act="approve"]').textContent, "承認");
  assert.strictEqual(act().querySelector('[data-act="reject"]').textContent, "差し戻し");
  ok("待确认：承認 / 修正して承認 / 差し戻し 及提示是日语，服务端错误原样");
  await P.go("#run=" + encodeURIComponent("review.json"));
  t = scanJa(P, "待确认：到上限");
  assert(t.includes("これ以上差し戻せません"), "到上限提示没有译");
  // 不存在的运行
  await P.go("#run=" + encodeURIComponent("nope.json"));
  t = scanJa(P, "不存在的运行");
  assert(t.includes("この実行が見つかりません"));
  // 回列表
  P.click(d.getElementById("back-list"), "回列表");
  await P.settle(60); await P.poll();
  scanJa(P, "回到列表");
  ok("打不开的运行、回到列表：日语");
  assert.deepStrictEqual(P.errors, [], "页面报错：" + P.errors.join(" | "));
  P.close();

  // ---------- 3. 只读打开（没有查看服务），出错和停在运行中的记录 ----------
  // file:// 下 jsdom 没有 localStorage；用一个不是本机、也没有 trace-live 标记的地址，页面同样走离线只读模式
  const STATIC_URL = "http://viewer.test/trace_view.html";
  for (const [label, trace] of [["出错的记录", ERR_TRACE], ["停在运行中的记录", STALE_TRACE]]) {
    const Q = openPage(STATIC_URL, { sample: trace, storage: { ui_lang: "ja" } });
    await Q.settle(80);
    assert.strictEqual(Q.d.documentElement.lang, "ja", "localStorage 里存的 ja 应该生效");
    let tx = scanJa(Q, label);
    clickAllNodes(Q, label);
    tx = Q.texts();
    assert(tx.includes("各位先说说接口怎么分") || tx.includes("模型超时：连接被重置") || tx.includes("发言"), label + "：模型结果 / 步骤名应该原样");
    // 示例下拉
    for (const v of ["fake", "running"]) {
      Q.d.getElementById("pick").value = v;
      Q.d.getElementById("pick").dispatchEvent(new Q.w.Event("change", { bubbles: true }));
      tx = scanJa(Q, label + " 示例 " + v);
      assert(tx.includes("同梱されていません"), "没有内置示例的提示没有译");
    }
    assert.deepStrictEqual(Q.errors, [], "页面报错：" + Q.errors.join(" | "));
    Q.close();
  }
  ok("只读打开（localStorage 里存着 ja）：出错的记录、停在运行中的记录，概况和每个节点都没有中文界面文字");
  {
    // 出错记录里的数据：模型结果、服务端错误原文、vars 值照旧
    const Q = openPage(STATIC_URL, { sample: ERR_TRACE, storage: { ui_lang: "ja" } });
    await Q.settle(80);
    Q.click(Q.d.querySelector('#flow .node[data-line="' + LINE.impl + '"]'), "实现");
    const tx = Q.texts();
    ["模型超时：连接被重置", "第 5 步失败：模型超时（服务端原文）", "登录接口写完了", "做一个登录接口"].forEach((s) => assert(tx.includes(s), "数据没有原样显示：" + s));
    assert(tx.includes("エラーの原因：") && tx.includes("フォーマット"), "界面文字没有译");
    Q.close();
  }
  ok("数据原样：模型结果、服务端错误、入口参数照旧是中文，旁边的界面文字是日语");

  // ---------- 汇总 ----------
  ok("日语模式共扫了 " + seen.length + " 个页面状态；字典里 " + FRAGS.size + " 段中文界面文字一段都没出现");
})().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
