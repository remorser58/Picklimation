"""Web chat evidence shared by the Aside and loopback CDP transports."""
import json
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
    guards: list[str]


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
  const turns = messages.map(el => [el.getAttribute('data-message-author-role') || el.getAttribute('data-message-role'), el.innerText || el.textContent || '']);
  const value = () => field?.value ?? field?.innerText ?? '';
  const chat = new RegExp(%CHAT%, 'i');
  const foreign = new RegExp(%FOREIGN%, 'i');
  const describe = el => ['id', 'name', 'aria-label', 'placeholder', 'data-testid']
    .map(key => el?.getAttribute(key) || '').join(' ');
  const isChat = () => {
    if (!field || !chat.test(describe(field))) return false;
    for (let el = field; el && el !== document.body; el = el.parentElement) {
      if (foreign.test(describe(el))) return false;
    }
    return true;
  };
  const composer = !notices.length && isChat() && send.length === 1;
  const guards = [...notices.map(text), ...buttons.map(label)];
  const inline = () => scope ? all(scope, '[role="status"], [data-testid*="quota"], [data-testid*="approval"], [data-testid*="jelly"]') : [];
  guards.push(...inline().map(text));
  const last = messages.at(-1);
  const status = last?.getAttribute('data-status');
  const failed = ['failed', 'cancelled', 'error', 'interrupted'].includes(status);
  const streaming = last?.matches('[data-streaming="true"], [data-status="streaming"], [data-status="in_progress"]');
  const finished = !failed && !streaming && ['complete', 'completed', 'done'].includes(status);
  const revision = JSON.stringify([location.href, turns, guards]);
""".replace("%CHAT%", json.dumps(native_input.CHAT)).replace("%FOREIGN%", json.dumps(native_input.FOREIGN))

INSPECT = r"() => {" + _SURFACE + r"""
  return {app_open:true, has_composer:!!composer, busy:busy || !!streaming, failed, draft:!!value(), finished,
          url:location.href, title:document.title, turns, guards,
          texts:turns.map(t => t[1]), buttons:buttons.map(label)};
}"""

SEND = r"promptText => {" + _SURFACE + r"""
  if (!composer || busy || value() || revision !== promptText.revision)
    return {ok:false, code:'browser_page_changed'};
  const prompt = promptText.text;
  field.focus();
  if (!isChat() || document.activeElement !== field || !scope.contains(field) || value() ||
      all(document, noticeSelector).length || location.href !== promptText.url)
    return {ok:false, code:'browser_page_changed'};
  if (field.isContentEditable) field.textContent = prompt;
  else {
    const proto = field.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(field, prompt);
  }
  field.dispatchEvent(new InputEvent('input', {bubbles:true, data:prompt, inputType:'insertText'}));
  const button = send[0];
  if (!isChat() || document.activeElement !== field || !scope.contains(field) || !scope.contains(button) ||
      !field.isConnected || !button.isConnected || !visible(button) || button.disabled ||
      button.getAttribute('aria-disabled') === 'true' || value() !== prompt ||
      label(button) !== guards[notices.length + buttons.indexOf(button)] ||
      location.href !== promptText.url || all(document, noticeSelector).length ||
      JSON.stringify([...all(scope, 'button, [role="button"]').map(label), ...inline().map(text)]) !== JSON.stringify(guards))
    return {ok:false, code:'browser_page_changed'};
  button.click();
  return {ok:true};
}"""
