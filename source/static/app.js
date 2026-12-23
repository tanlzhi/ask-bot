"use strict";
const $ = selector => document.querySelector(selector);
const input = $("textarea"), log = $("#messages"), dialog = $("dialog");
const labels = { BOT: "小问在线", CLARIFYING: "小问在线", QUEUED: "等待人工处理", HUMAN: "人工处理中", CLOSED: "工单已结束" };
const shortcuts = [
  ["doc", "如何下载电子发票？"], ["truck", "下单后多久发货？"],
  ["return", "怎么申请退货？"], ["pin", "如何修改收货地址？"]
];
let cid, state, demo, model, busy = false, lastSeq = 0, retryJob, activeTicket;
const node = (tag, text, cls) => {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (cls) el.className = cls;
  return el;
};
function icon(key) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns,"svg"), use = document.createElementNS(ns,"use");
  use.setAttribute("href","#i-"+key);
  svg.setAttribute("aria-hidden","true");
  svg.append(use);
  return svg;
}
function button(text, fn, cls) {
  const el = node("button", text, cls);
  el.onclick = fn;
  el.disabled = busy;
  return el;
}
function info(title, meta, body) {
  $("dialog h2").textContent = title;
  $("dialog small").textContent = meta;
  $("dialog p").textContent = body;
  dialog.showModal();
}
$("#dismiss").onclick = () => dialog.close();
$("#privacy").onclick = () => info("隐私与使用说明", demo ? "示例环境 · 规则为虚构" : "公开知识库",
  "对话和工单保存在服务端。本浏览器通过 7 天有效的 Cookie 访问记录；清除 Cookie 只会失去访问权，不会删除服务端数据。请勿在共享设备上输入隐私信息。\n\n" +
  "这里只提供通用说明，不查询个人记录或办理退款。依据不足或需要人工核验时会创建本地工单，由运营人员在服务器上处理，并非即时在线坐席。\n\n" +
  (model ? "已开启模型核验，命中知识的问题经基础脱敏后可能发送至配置的模型服务。" : "当前采用本地检索，不调用外部模型。"));
function drawer(open) {
  $("#side").classList.toggle("open", open);
  $("#shade").hidden = !open;
}
$("#menu").onclick = () => drawer(true);
$("#shade").onclick = () => drawer(false);
document.addEventListener("keydown", e => { if (e.key === "Escape") drawer(false); });

async function api(path, data) {
  const response = await fetch("/v1/conversations" + path, {
    signal: AbortSignal.timeout(18000),
    ...(data ? {method: "POST", headers: {"Content-Type":"application/json", "X-Ask-Client":"web"},
                body: JSON.stringify(data)} : {})
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "请求未完成");
  return payload;
}
function controls() {
  input.disabled = !cid || state === "CLOSED";
  input.readOnly = busy;
  input.placeholder = state === "CLOSED" ? "工单已结束，请新建对话" : activeTicket ? "向工单补充信息…" : "请输入你的问题…";
  $("#send").disabled = busy || input.disabled || !input.value.trim();
  $("#new").disabled = busy;
  document.querySelectorAll("nav button,#messages button,#shortcuts button").forEach(b => b.disabled = busy);
  $("#handoff").disabled = busy || !cid;
  $("#counter").textContent = input.value.length + " / 500";
  $("#handoff").hidden = Boolean(activeTicket);
  $("#state").textContent = labels[state] || "连接中";
  $("#state").classList.toggle("manual", !!activeTicket);
}
function fail(error, job) {
  $("#error span").textContent = error instanceof TypeError || error.name === "TimeoutError" ?
    "未能确认结果，请检查网络后重试。" : error.message;
  $("#error").hidden = false;
  retryJob = job;
}
$("#retry").onclick = () => retryJob?.();
async function run(job) {
  if (busy) return;
  busy = true;
  $("#error").hidden = true;
  controls();
  try { await job(); }
  catch (e) { fail(e, () => run(job)); }
  finally { busy = false; controls(); }
}
function bottom() { $("#scroll").scrollTop = $("#scroll").scrollHeight; }
function addMessage(msg, pending=false) {
  const self = msg.role === "user";
  const wrap = node("article", null, msg.role);
  if (!self) {
    if (msg.role === "human") wrap.append(icon("help"));
    else {
      const avatar = node("img");
      avatar.src = "/static/ask.svg";
      avatar.alt = "";
      wrap.append(avatar);
    }
  }
  const content = node("div");
  if (msg.role === "human") content.append(node("small", "人工客服"));
  content.append(node("div", msg.text, pending ? "bubble pending" : "bubble"));
  for (const ref of msg.citations || []) {
    const link = button(`${ref.title} · ${ref.version} · ${ref.section}`, () => run(async () => {
      const item = await api(`/${cid}/citations/${msg.seq}`);
      info(item.title, `${item.version} · ${item.section} · ${item.valid_from} 起生效`, item.answer);
    }), "reference");
    link.prepend(icon("doc"));
    link.append(icon("next"));
    content.append(link);
  }
  if (msg.action === "answer") {
    const row = node("div", null, "feedback");
    for (const [key, value] of [["helpful","有用"], ["unresolved","未解决"]]) {
      const b = button(value, () => run(async () => {
        await api(`/${cid}/messages/${msg.seq}/feedback`, {rating:key});
        msg.rating = key;
        row.querySelectorAll("button").forEach(el => el.classList.toggle("chosen", el === b));
      }));
      b.classList.toggle("chosen", msg.rating === key);
      row.append(b);
    }
    content.append(row);
  }
  if (msg.action === "clarify" && msg.seq === lastSeq && state === "CLARIFYING") {
    for (const option of ["网页端","手机端"]) content.append(button(option, () => send(option), "option"));
  }
  wrap.append(content);
  log.append(wrap);
  return wrap;
}
async function menu() {
  const data = await api("");
  demo = data.demo;
  model = data.model;
  $("#notice").textContent = (demo ? "示例知识，仅供体验 · " : "") +
    (model ? "启用模型核验 · " : "") + "请勿发送密码、验证码或个人敏感信息";
  $("#shortcuts").hidden = !demo;
  $("#sessions").replaceChildren();
  for (const item of data.conversations) {
    const b = button(null, () => run(() => show(item.id)), item.id === cid ? "selected" : "");
    b.append(icon("chat"), node("span", item.title || "新对话"));
    $("#sessions").append(b);
  }
  return data.conversations;
}
async function show(id) {
  drawer(false);
  const data = await api(`/${id}/messages`);
  if (cid !== id) input.value = "";
  cid = id;
  state = data.state;
  activeTicket = data.ticket_id;
  lastSeq = data.messages.at(-1)?.seq || 0;
  $("#welcome").hidden = !!lastSeq;
  log.replaceChildren();
  data.messages.forEach(m => addMessage(m));
  bottom();
  await menu();
}
async function newChat() {
  await show((await api("", {})).id);
}
$("#new").onclick = () => run(newChat);
function send(text, manual=false) {
  if (!text.trim() || busy || !cid || state === "CLOSED") return;
  const id = cid;
  const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), x => x.toString(16).padStart(2,"0")).join("");
  run(async () => {
    if (id !== cid) return;
    $("#welcome").hidden = true;
    const question = addMessage({role:"user",text});
    const wait = addMessage({role:"bot",text: activeTicket || manual ? "正在提交…" : "正在查找答案…"}, true);
    bottom();
    try {
      await api(`/${id}/${manual ? "handoffs" : "messages"}`, {
        client_message_id:key, ...(manual ? {} : {text})
      });
      input.value = "";
      await show(id);
      if (window.innerWidth > 720) input.focus();
    } finally {
      question.remove();
      wait.remove();
      $("#welcome").hidden = !!lastSeq;
    }
  });
}
$("#handoff").onclick = () => send("转人工", true);
for (const [symbol, question] of shortcuts) {
  const btn = button(null, () => send(question), symbol);
  btn.append(icon(symbol), node("span",question), icon("next"));
  $("#shortcuts").append(btn);
}
$("#form").onsubmit = e => { e.preventDefault(); send(input.value); };
input.oninput = () => { $("#error").hidden = true; controls(); };
input.onkeydown = e => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    send(input.value);
  }
};
setInterval(async () => {
  if (busy || !activeTicket || state === "CLOSED" || document.hidden) return;
  const id = cid, seq = lastSeq;
  try {
    const data = await api(`/${id}/messages?after_seq=${seq}`);
    if (id !== cid || busy || seq !== lastSeq || !data.messages.length) return;
    state = data.state;
    lastSeq = data.messages.at(-1).seq;
    data.messages.forEach(m => addMessage(m));
    bottom();
    controls();
  } catch (e) { if (!busy && cid === id) fail(e, () => run(() => show(id))); }
}, 4000);
run(async () => {
  const items = await menu();
  if (items.length) await show(items[0].id);
  else await newChat();
});
