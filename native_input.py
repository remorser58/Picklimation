"""Native chat controls. Only an identified chat field and a distinct Send may be used."""
import re
import unicodedata
from typing import Final, TypedDict
import xml.etree.ElementTree as ET


SEND: Final = r"^(?:send(?: message)?|(?:메시지\s*)?(?:보내기|전송))$"
CHAT: Final = r"composer|chat|message|prompt|메시지|채팅|질문|대화"
FOREIGN: Final = r"search|password|passcode|verification|phone|otp|검색|비밀번호|인증|전화번호"
ASSISTANT: Final = (r"(?:^|[./:_-])(?:assistant(?:[_-]?(?:message|answer|reply|response))?|답변"
                    r"|(?:bot|ai|incoming|received)[_-]?(?:message|answer|response))"
                    r"(?:[_-]?(?:text|body|content))?(?:[._-][0-9]+)?$")
MESSAGE: Final = r"(?:^|[./:_-])(?:message|bubble|chat|메시지)(?:[_-]?(?:text|body|content))?(?:[._-][0-9]+)?$"


class _TextRows(TypedDict):
    texts: list[str]
    buttons: list[str]


class Transcript(_TextRows, total=False):
    has_composer: bool
    has_draft: bool
    has_roles: bool
    assistant_texts: list[str]
    message_texts: list[str]


class AndroidScreen(_TextRows):
    app_open: bool
    has_composer: bool
    busy: bool
    assistant_texts: list[str]
    message_texts: list[str]
    labels: list[str]
    composer_bounds: str | None
    send_bounds: str | None
    composer_id: str | None
    composer_focused: bool
    composer_text: str


def center(bounds: str) -> tuple[int, int] | None:
    match = re.fullmatch(r"\[([0-9]{1,6}),([0-9]{1,6})\]\[([0-9]{1,6}),([0-9]{1,6})\]", bounds)
    if match:
        x1, y1, x2, y2 = map(int, match.groups())
        if x1 < x2 and y1 < y2:
            return (x1 + x2) // 2, (y1 + y2) // 2
    return None


def android_screen(root: ET.Element, package: str) -> AndroidScreen:
    """Keep editable values private and separate message nodes from action labels."""
    packages = {node.get("package") for node in root.iter("node") if node.get("package")}
    screen: AndroidScreen = {
        "app_open": packages == {package}, "has_composer": False, "texts": [], "buttons": [],
        "assistant_texts": [], "message_texts": [], "labels": [], "busy": False,
        "composer_bounds": None, "send_bounds": None, "composer_id": None, "composer_text": "",
        "composer_focused": False,
    }
    if not screen["app_open"]:
        return screen
    fields, sends = [], []
    for node in root.iter("node"):
        if node.get("package") != package or node.get("visible-to-user") == "false":
            continue
        cls = node.get("class", "")
        value = node.get("text", "")
        desc = node.get("content-desc", "").strip()
        name = node.get("resource-id", "").rsplit("/", 1)[-1]
        enabled = node.get("enabled", "true") == "true"
        if cls.endswith("EditText") or node.get("editable") == "true":
            if enabled:
                fields.append((node, " ".join([name, desc, node.get("hint", "")])))
            continue
        if cls.endswith("ProgressBar"):
            screen["busy"] = True
        text = value.strip()
        if desc:
            screen["labels"].append(desc)
        if cls.endswith("Button") or node.get("clickable") == "true":
            label = desc or text
            if label:
                screen["buttons"].append(label)
            if text and text != desc:
                screen["labels"].append(text)
            if label and all(re.fullmatch(SEND, s, re.I) for s in (text, desc) if s):
                sends.append(node.get("bounds", "") if enabled and node.get("clickable") == "true" else None)
        elif text:
            screen["texts"].append(text)
            if re.search(ASSISTANT, name, re.I):
                screen["assistant_texts"].append(value)
            if re.search(MESSAGE, name, re.I):
                screen["message_texts"].append(text)
    if len(fields) == 1 and len(sends) <= 1:
        field, label = fields[0]
        bounds = field.get("bounds", "")
        if (field.get("password") != "true" and center(bounds) and not re.search(FOREIGN, label, re.I)
                and (sends or re.search(CHAT, label, re.I))):
            value = "" if field.get("showing-hint-text") == "true" else field.get("text", "")
            screen.update(has_composer=True, composer_bounds=bounds, composer_id=field.get("resource-id", ""),
                          composer_focused=field.get("focused") == "true", composer_text=value,
                          send_bounds=sends[0] if sends else None)
    return screen


JXA: Final = r"""
ObjC.import("Foundation");
const cfg = %CONFIG%;
const events = Application("System Events");
const sendLabel = new RegExp(cfg.send, "i");
const chatLabel = new RegExp(cfg.chat, "i");
const foreignLabel = new RegExp(cfg.foreign, "i");
const assistant = new RegExp(cfg.assistant, "i");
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
                assistant_texts:[], message_texts:[], busy:false, window_title:title, pid:proc.unixId()};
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
      if (assistant.test(id)) view.assistant_texts.push(text);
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
      && sends.length <= 1 && (sends.length || chatLabel.test(field.label))) {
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
  first.composer.value = prompt;
  delay(0.15);
  const fresh = screen(proc);
  if (fresh.blocked || !fresh.composer || !fresh.send || !fresh.send.enabled()
      || fresh.view.window_title !== first.view.window_title || !fresh.composer.focused()
      || fresh.composer.value() !== prompt || !proc.frontmost()) return refuse("device_composer_unavailable");
  fresh.send.click();
  for (let n = 0; n < 10 && proc.frontmost(); n++) {
    delay(0.15);
    if (fresh.composer.value() === "") return JSON.stringify({ok:true});
  }
  return refuse("device_unavailable");
}
"""


def folded(text: str) -> str:
    return re.sub(r"[\s\u200b-\u200d\ufeff]", "", unicodedata.normalize("NFKC", text).casefold())


def _extension(old: list[str], new: list[str]) -> list[str]:
    """Preserve message order and tolerate only a rolling window at its size limit."""
    if new[:len(old)] == old:
        return new[len(old):]
    if len(new) == 20:
        for size in range(min(len(old), len(new)) - 1, 0, -1):
            if old[-size:] == new[:size]:
                return new[size:]
    return []


def reply(before: Transcript, current: Transcript, prompt: str) -> str | None:
    """Use assistant nodes first. Unlabelled text requires an intact conversation."""
    question = folded(prompt)
    if not question or not current.get("has_composer") or current.get("has_draft"):
        return None
    answers = _extension(before.get("assistant_texts", []), current.get("assistant_texts", []))
    if answers:
        # A newly appended assistant row may repeat a previous answer or quote the request.
        if (len(answers) != 1 or not answers[0].strip() or folded(answers[0]) == question
                or re.search(r"(?:\.{3}|…|▍|▌)$", answers[0].strip())):
            return None
        return answers[0]
    if current.get("has_roles") or before.get("assistant_texts") or current.get("assistant_texts"):
        return None
    messages = _extension(before.get("message_texts", []), current.get("message_texts", []))
    if len(messages) == 2 and folded(messages[0]) == question:
        answers = messages[1:]
    else:
        old, new = before["texts"], current["texts"]
        added = _extension(old, new)
        buttons = current["buttons"]
        if sum(bool(re.fullmatch(SEND, b.strip(), re.I)) for b in buttons) != 1:
            return None
        if len(added) == 2 and folded(added[0]) == question:
            answers = added[1:]
        elif ("assistant_texts" not in current and old and new[:len(old)] == old
              and buttons == before["buttons"]):
            # Older screen_read payloads only expose an ordered transcript and controls.
            answers = added
    if len(answers) != 1:
        return None
    text = answers[0]
    candidate = re.sub(r"^(?:you|me|user|나|사용자)[:：]", "", folded(text))
    if (not candidate or candidate in question or question in candidate
            or text in current["buttons"] or text in before["texts"]
            or re.search(r"(?:\.{3}|…|▍|▌)$", text.strip())
            or re.fullmatch(r"(?:\d{1,2}:\d{2}(?:am|pm)?|loading|sending|sent|delivered|copied|read|"
                            r"newchat|settings|today|yesterday|전송됨|읽음|복사됨|설정|오늘|어제)", candidate)):
        return None
    return text
