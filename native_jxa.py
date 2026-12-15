"""Accessibility reader and sender for the selected native chat process."""
from typing import Final


JXA: Final = r"""
ObjC.import("Foundation");
const cfg = %CONFIG%;
const events = Application("System Events");
const sendLabel = new RegExp(cfg.send, "i");
const chatLabel = new RegExp(cfg.chat, "i");
const foreignLabel = new RegExp(cfg.foreign, "i");
const assistant = new RegExp(cfg.assistant, "i");
const user = new RegExp(cfg.user, "i");
const message = new RegExp(cfg.message, "i");
function attr(el, key) {
  const a = el.attributes.byName(key);
  return a.exists() ? a.value() : null;
}
function folded(text) {
  return text.normalize("NFKC").toLowerCase().replace(/[\s\u200b-\u200d\ufeff]/g, "");
}
function screen(proc) {
  const closed = {app_open:false, has_composer:false, texts:[], buttons:[]};
  if (!proc || !proc.frontmost() || !proc.windows.length) return {view:closed};
  const win = proc.windows[0];
  const title = String(win.name() || "");
  const matchesApp = name => cfg.identity.includes(name.trim().toLowerCase());
  let identified = !cfg.mirroring || matchesApp(title);
  const view = {app_open:true, has_composer:false, texts:[], buttons:[], labels:[],
                turns:[], assistant_texts:[], message_texts:[], busy:false, window_title:title, pid:proc.unixId()};
  const fields = [], sends = [], scrolls = [];
  let modal = false;
  for (const el of win.entireContents()) {
    const role = el.role();
    if (role === "AXSheet" || role === "AXDialog") modal = true;
    if (role === "AXProgressIndicator" || role === "AXBusyIndicator") view.busy = true;
    if (role === "AXScrollArea") scrolls.push(el);
    if (cfg.mirroring && role === "AXGroup" && attr(el, "AXIdentifier") === cfg.appId) identified = true;
    if (cfg.mirroring && role === "AXApplication") {
      identified = identified || matchesApp(String(el.name() || el.description() || el.title() || ""));
    }
    if (role === "AXStaticText" || role === "AXTextView") {
      const text = String(el.value() || el.description() || el.title() || "");
      if (!text.trim()) continue;
      view.texts.push(text);
      const id = String(attr(el, "AXIdentifier") || "");
      if (assistant.test(id)) {
        const state = String(attr(el, "AXValueDescription") || "");
        view.finished = cfg.completed.includes(folded(state)) && !attr(el, "AXBusy");
        view.assistant_texts.push(text);
        view.turns.push(["assistant", text]);
      } else if (user.test(id)) view.turns.push(["user", text]);
      else if (message.test(id)) view.turns.push(["unknown", text]);
      if (message.test(id)) view.message_texts.push(text);
    } else if (role === "AXButton") {
      const labels = [el.name(), el.title(), el.description()].filter(Boolean).map(s => String(s).trim());
      if (labels.length) {
        if (labels.some(s => cfg.busy.includes(folded(s)))) view.busy = true;
        if (labels.some(s => cfg.approvals.includes(folded(s)))) modal = true;
        view.buttons.push(labels[0]);
        view.labels.push(...labels);
        if (labels.some(s => sendLabel.test(s)) && labels.every(s => sendLabel.test(s) || /^(button|버튼)$/i.test(s))) sends.push(el);
      }
    } else if ((role === "AXTextArea" || role === "AXTextField") && el.enabled()) {
      const label = [attr(el, "AXIdentifier"), attr(el, "AXPlaceholderValue"), el.subrole(),
                     el.description(), el.title()].filter(Boolean).join(" ");
      fields.push({el, label});
    }
  }
  if (!identified || !proc.frontmost()) return {view:closed};
  const field = fields.length === 1 ? fields[0] : null;
  if (!modal && field && !foreignLabel.test(field.label) && !/secure/i.test(field.label)
      && !foreignLabel.test(title) && sends.length <= 1 && chatLabel.test(field.label)) {
    view.has_composer = true;
    view.has_draft = field.el.value() !== "";
  }
  const content = folded(view.texts.concat(view.labels).join("\n"));
  const blocked = modal || view.busy || cfg.blocked.some(m => content.includes(folded(m)))
    || (cfg.spend && new RegExp(cfg.spend, "i").test(content));
  return {view, blocked, composer:view.has_composer ? field.el : null, send:sends[0], scrolls};
}
function run() {
  const procs = events.processes.whose({bundleIdentifier:cfg.bundle})();
  const proc = procs.length === 1 ? procs[0] : null;
  const first = screen(proc);
  if (cfg.action === "inspect") return JSON.stringify(first.view);
  const refuse = code => JSON.stringify({ok:false, code});
  if (!first.view.app_open || (cfg.pid && cfg.pid !== first.view.pid)
      || (cfg.title !== null && cfg.title !== first.view.window_title)) return refuse("device_app_not_running");
  if (first.blocked) return refuse("device_action_forbidden");
  if (cfg.action === "scroll_up" || cfg.action === "scroll_down") {
    const name = cfg.action === "scroll_up" ? "AXScrollUpByPage" : "AXScrollDownByPage";
    const areas = first.scrolls.filter(el => el.actions.byName(name).exists());
    if (areas.length !== 1 || !proc.frontmost()) return refuse("device_action_forbidden");
    areas[0].actions.byName(name).perform();
    return JSON.stringify({ok:true});
  }
  if (cfg.action !== "send" || !first.composer || first.view.has_draft) return refuse("device_composer_unavailable");
  const bytes = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
  const prompt = $.NSString.alloc.initWithDataEncoding(bytes, $.NSUTF8StringEncoding).js;
  first.composer.focused = true;
  delay(0.05);
  if (!prompt || !proc.frontmost() || !first.composer.focused() || first.composer.value() !== "") {
    return refuse("device_composer_unavailable");
  }
  const focused = screen(proc);
  if (focused.blocked || !focused.composer || focused.view.has_draft || !focused.composer.focused()
      || focused.view.window_title !== first.view.window_title
      || JSON.stringify(focused.view.turns) !== JSON.stringify(first.view.turns)) return refuse("device_composer_unavailable");
  focused.composer.value = prompt;
  delay(0.15);
  const fresh = screen(proc);
  if (fresh.blocked || !fresh.composer || !fresh.send || !fresh.send.enabled()
      || fresh.view.window_title !== first.view.window_title || !fresh.composer.focused()
      || JSON.stringify(fresh.view.turns) !== JSON.stringify(first.view.turns)
      || fresh.composer.value() !== prompt || !proc.frontmost()) return refuse("device_composer_unavailable");
  fresh.send.click();
  for (let n = 0; n < 10 && proc.frontmost(); n++) {
    delay(0.15);
    if (fresh.composer.value() === "") return JSON.stringify({ok:true});
  }
  return refuse("device_unavailable");
}
"""
