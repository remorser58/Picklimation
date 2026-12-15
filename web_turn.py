"""Web chat evidence shared by the Aside and loopback CDP transports."""
from typing import TypedDict

import native_input


class Status(TypedDict):
    ready: bool
    code: str
    provider: str
    transport: str


class Summary(Status, total=False):
    approval_prompt: str | None


class Observation(Summary, native_input.Transcript, total=False):
    url: str
    title: str
    turns: list[list[str]] | None
    guards: list[str]
    finished: bool


# Inspect only chat controls, messages and active notices. Marketing copy and
# historical messages are neither approval prompts nor assistant responses.
_SURFACE = r"""
  const visible = el => {
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0 && getComputedStyle(el).visibility !== 'hidden';
  };
  const all = (scope, selector) => [...scope.querySelectorAll(selector)].filter(visible);
  const text = el => (el.innerText || el.textContent || '').trim();
  const fields = all(document, 'textarea, [contenteditable="true"], input[type="text"]')
    .filter(el => !el.disabled && !el.readOnly && !el.closest('[role="search"], [role="dialog"]'));
  const field = fields.length === 1 ? fields[0] : null;
  const scope = field?.closest('form, [role="form"], [data-testid*="composer"]') || field?.parentElement;
  const label = el => (el.getAttribute('aria-label') || text(el)).trim();
  const buttons = scope ? all(scope, 'button, [role="button"]') : [];
  const send = buttons.filter(el => /^(send( message)?|전송|보내기|메시지 (전송|보내기))$/i.test(label(el)));
  const noticeSelector = '[role="dialog"], dialog[open], [role="alert"], [role="alertdialog"], [aria-live="assertive"]';
  const notices = all(document, noticeSelector);
  const busy = all(document, '[aria-busy="true"], [data-testid*="stop"], button[aria-label*="Stop"], button[aria-label*="중지"]').length > 0;
  const messages = all(document, '[data-message-author-role], [data-message-role]');
  const turns = messages.map(el => [el.getAttribute('data-message-author-role') || el.getAttribute('data-message-role'), text(el)]);
  const value = () => field?.value ?? field?.innerText ?? '';
  const chat = field?.closest('[data-testid*="chat"], [data-testid*="composer"], [role="log"]') ||
    /chat|message|prompt|메시지|질문|채팅/i.test([field?.placeholder,field?.getAttribute('aria-label')].join(' '));
  const composer = !notices.length && field && (chat || turns.length > 0) && send.length === 1;
  const guards = [...notices.map(text), ...buttons.map(label)];
  const inline = () => scope ? all(scope, '[role="status"], [data-testid*="quota"], [data-testid*="approval"], [data-testid*="jelly"]') : [];
  guards.push(...inline().map(text));
  const last = messages.at(-1);
  const finished = !!last?.matches('[data-status="complete"], [data-status="completed"], [data-streaming="false"]');
  const revision = JSON.stringify([location.href, turns, guards]);
"""

INSPECT = r"() => {" + _SURFACE + r"""
  return {app_open:true, has_composer:!!composer, busy, draft:!!value(), finished,
          url:location.href, title:document.title, turns, guards,
          texts:turns.map(t => t[1]), buttons:buttons.map(label)};
}"""

SEND = r"promptText => {" + _SURFACE + r"""
  if (!composer || busy || value() || revision !== promptText.revision)
    return {ok:false, code:'browser_page_changed'};
  const prompt = promptText.text;
  field.focus();
  if (field.isContentEditable) field.textContent = prompt;
  else {
    const proto = field.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(field, prompt);
  }
  field.dispatchEvent(new InputEvent('input', {bubbles:true, data:prompt, inputType:'insertText'}));
  const button = send[0];
  if (!field.isConnected || !button.isConnected || !visible(button) || button.disabled ||
      button.getAttribute('aria-disabled') === 'true' || value() !== prompt ||
      label(button) !== guards[notices.length + buttons.indexOf(button)] ||
      location.href !== promptText.url || all(document, noticeSelector).length ||
      JSON.stringify([...all(scope, 'button, [role="button"]').map(label), ...inline().map(text)]) !== JSON.stringify(guards))
    return {ok:false, code:'browser_page_changed'};
  button.click();
  return {ok:true};
}"""


class Reply:
    """Accumulate consecutive observations for one request on one page."""

    def __init__(self, before: Observation, prompt: str) -> None:
        self.before = before
        self.prompt = prompt
        self.candidate = ""
        self.repeats = 0
        self.generated = False

    def observe(self, snap: Observation) -> tuple[str, str | None] | None:
        """Return a terminal outcome only when this turn can be distinguished."""
        if snap["url"] != self.before["url"]:
            return "uncertain", None
        if snap["code"] == "browser_provider_busy":
            self.generated = True
            self.candidate = ""
            self.repeats = 0
            return None
        if snap["code"] != "ready":
            return "uncertain", None
        if self.before["turns"] is not None:
            prior, current = self.before["turns"], snap["turns"]
            if current is None or current[:len(prior)] != prior:
                return "uncertain", None
            new = current[len(prior):]
            if not new:
                self.repeats = 0
                return None
            if new[0] != ["user", self.prompt.strip()] or len(new) > 2:
                return "uncertain", None
            if len(new) == 1:
                self.repeats = 0
                return None
            role, answer = new[1]
            if role != "assistant":
                return "uncertain", None
            if not (self.generated or snap.get("finished")):
                self.repeats = 0
                return None
        else:
            # A text-only transcript follows the same strict rules as a device screen.
            answer = native_input.reply(self.before, snap, self.prompt)
            if answer is None:
                self.repeats = 0
                return None
        if not answer.strip() or answer.strip() == self.prompt.strip():
            self.repeats = 0
            return None
        self.repeats = self.repeats + 1 if answer == self.candidate else 0
        self.candidate = answer
        return ("completed", answer) if self.repeats >= 2 else None
