let token = "",
  current = null,
  lastFactsVersion = "";
const $ = (id) => document.getElementById(id);
function message(text, error = false) {
  $("status").textContent = text;
  $("status").className = "status" + (error ? " error" : "");
}
async function api(path, data, method) {
  const response = await fetch(path, {
    method: method || (data ? "POST" : "GET"),
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: "Bearer " + token } : {}),
    },
    ...(data ? { body: JSON.stringify(data) } : {}),
  });
  let result;
  try {
    result = await response.json();
  } catch {
    throw Error("服务响应无法读取，请检查后端状态。");
  }
  if (!response.ok)
    throw Error(
      result.error?.message ||
        result.message ||
        JSON.stringify(result.detail || result),
    );
  return result;
}
async function login() {
  try {
    const body = {
      username: $("username").value,
      password: $("password").value,
    };
    const result = await api("/api/auth/login", body);
    token = result.token;
    $("account").textContent = "已登录 " + body.username;
    message("可以开始。令牌只保存在当前页面内存中。");
  } catch (e) {
    message(e.message, true);
  }
}
$("login").onclick = () => login();
document.querySelectorAll(".example").forEach(
  (b) =>
    (b.onclick = () => {
      $("question").value = b.dataset.text;
    }),
);
function textFor(data) {
  const a = data.analysis || {};
  if (a.status === "NEEDS_INFO")
    return "请补充：" + (a.extraction?.missingFields || []).join("、");
  if (a.status === "FAILED")
    return "分析未完成。请查看执行记录和错误原因，确认后再决定是否重新分析。";
  if (a.plan)
    return [
      a.plan.summary,
      ...a.plan.steps.map((s, i) => i + 1 + ". " + s),
      ...(a.plan.historyChecks || []).map((s) => "补充核对：" + s.action),
      a.plan.needsHuman ? "建议转人工核实。" : "建议待客服确认，尚未派单。",
    ].join("\n");
  return "工单已保存，等待后台分析。";
}
function render(data) {
  current = data;
  $("result").textContent = textFor(data);
  $("raw").textContent = JSON.stringify(data, null, 2);
  const refs = data.analysis?.sourceRefs || [];
  $("sources").replaceChildren();
  for (const ref of refs) {
    const el = document.createElement("div");
    el.className = "source";
    el.textContent =
      (ref.title || ref.sourceId || ref.id || "原文依据") +
      "\n" +
      (ref.excerpt || ref.quote || ref.text || ref.content || ref.action || "");
    $("sources").append(el);
  }
  $("checks").classList.remove("hidden");
  const version = data.ticket.id + ":" + data.ticket.version;
  if (version !== lastFactsVersion) {
    const facts = data.ticket?.diagnosticChecks || {};
    document
      .querySelectorAll("[data-check]")
      .forEach((c) => (c.checked = facts[c.dataset.check] === "confirmed"));
    lastFactsVersion = version;
  }
}
async function refresh() {
  if (!current?.ticket) return;
  try {
    const data = await api("/api/tickets/" + current.ticket.id);
    render(data);
    const a = data.analysis || {};
    message(
      "工单 #" +
        data.ticket.id +
        " · 版本 " +
        data.ticket.version +
        " · " +
        (a.status || "待分析"),
    );
    if (!a.terminal) setTimeout(refresh, 1600);
    else $("send").disabled = false;
  } catch (e) {
    message(e.message, true);
    $("send").disabled = false;
  }
}
$("send").onclick = async () => {
  if (!token) {
    message("请先登录。", true);
    return;
  }
  if (!$("question").value.trim()) {
    message("请描述你的问题。", true);
    return;
  }
  $("send").disabled = true;
  $("sources").replaceChildren();
  try {
    const family = $("family").value;
    const data = await api("/api/tickets", {
      title: $("question").value.slice(0, 50),
      description: $("question").value,
      deviceFamily: family,
      deviceModel: family === "printer" ? "HL-L2460DW" : "HM-PAD",
      softwareVersion: "1.0",
      connectionType: "wifi",
      requestId: crypto.randomUUID(),
    });
    render(data);
    message("工单已保存，后台正在分析。");
    refresh();
  } catch (e) {
    message(e.message, true);
    $("send").disabled = false;
  }
};
$("saveChecks")?.addEventListener("click", async () => {
  if (!current?.ticket) return;
  try {
    const checks = {};
    document
      .querySelectorAll("[data-check]")
      .forEach(
        (c) => (checks[c.dataset.check] = c.checked ? "confirmed" : "pending"),
      );
    const data = await api("/api/tickets/" + current.ticket.id + "/checks", {
      requestId: crypto.randomUUID(),
      expectedVersion: current.ticket.version,
      checks,
    });
    render(data);
    message("核对事实已保存，新版本等待分析。");
    refresh();
  } catch (e) {
    message(e.message, true);
  }
});
$("trace").onclick = async () => {
  try {
    let path;
    if (current?.ticket) path = "/api/tickets/" + current.ticket.id + "/trace";
    if (!path) return;
    const data = await api(path);
    $("raw").textContent = JSON.stringify(data, null, 2);
    $("details").open = true;
  } catch (e) {
    message(e.message, true);
  }
};
