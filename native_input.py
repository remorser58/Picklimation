"""Native chat controls. Only an identified chat field and a distinct Send may be used."""
import re
import unicodedata
from typing import Final, TypedDict
import xml.etree.ElementTree as ET


SEND: Final = r"^(?:send(?: message)?|(?:(?:피클에게|메시지|질문)\s*)?(?:보내기|전송))$"
# A Send button also appears on feedback forms. Require evidence on the field itself.
CHAT: Final = (r"(?:^|[^a-z0-9])(?:chat|conversation)(?:[ _.-]*(?:input|field|composer|message|prompt|text|box|edit))*"
               r"(?:$|[^a-z0-9])|채팅|대화(?:창|\s*입력)|(?:ask|질문하기)\s*(?:pickle|keyring|피클|키링)"
               r"|피클(?:에게|한테|과)\s*(?:무엇이든\s*)?(?:말|질문|물어|요청|메시지|대화)"
               r"|(?:^|\s)피클\s*메시지\s*입력")
FOREIGN: Final = (r"search|password|passcode|verification|phone|otp|feedback|support|contact|comment|review|report"
                  r"|recipient|invite|share|friend|받는\s*사람|친구|공유|초대|검색|비밀번호|인증|전화번호|문의|고객\s*센터|건의|피드백|신고|리뷰|댓글")
ASSISTANT: Final = (r"(?:^|[./:_-])(?:assistant(?:[_-]?(?:message|answer|reply|response))?|답변"
                    r"|(?:pickle|bot|ai|incoming|received)[_-]?(?:message|answer|response))"
                    r"(?:[_-]?(?:text|body|content))?(?:[._-][0-9]+)?$")
USER: Final = (r"(?:^|[./:_-])(?:user(?:[_-]?(?:message|prompt))?|outgoing[_-]?message|sent[_-]?message|사용자)"
               r"(?:[_-]?(?:text|body|content))?(?:[._-][0-9]+)?$")
MESSAGE: Final = r"(?:^|[./:_-])(?:message|bubble|chat|메시지)(?:[_-]?(?:text|body|content))?(?:[._-][0-9]+)?$"


RESPONSE_DONE: Final = ("completed", "complete", "done", "responsecomplete", "responsecompleted",
                        "피클답변완료", "답변작성완료", "답변완료", "응답완료", "생성완료", "답변생성완료")


class _TextRows(TypedDict):
    texts: list[str]
    buttons: list[str]


class Transcript(_TextRows, total=False):
    has_composer: bool
    has_draft: bool
    turns: list[list[str]] | None
    finished: bool
    busy: bool
    assistant_texts: list[str]
    message_texts: list[str]


class AndroidScreen(_TextRows):
    app_open: bool
    has_composer: bool
    busy: bool
    finished: bool
    turns: list[list[str]]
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
        "assistant_texts": [], "message_texts": [], "turns": [], "labels": [], "busy": False, "finished": False,
        "composer_bounds": None, "send_bounds": None, "composer_id": None, "composer_text": "",
        "composer_focused": False,
    }
    if not screen["app_open"]:
        return screen
    fields, sends = [], []
    parents = {child: parent for parent in root.iter() for child in parent}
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
                hint = node.get("hint", "") or (value if node.get("showing-hint-text") == "true" else "")
                fields.append((node, " ".join([name, desc, hint])))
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
                # Only state attached to this message may certify the final text.
                state = node.get("state-description") or node.get("stateDescription") or desc
                screen["finished"] = folded(state) in RESPONSE_DONE and node.get("busy") != "true"
                screen["assistant_texts"].append(value)
                screen["turns"].append(["assistant", value])
            elif re.search(USER, name, re.I):
                screen["turns"].append(["user", value])
            elif re.search(MESSAGE, name, re.I):
                screen["turns"].append(["unknown", value])
            if re.search(MESSAGE, name, re.I):
                screen["message_texts"].append(text)
    if len(fields) == 1 and len(sends) <= 1:
        field, label = fields[0]
        # A feedback form can reuse the chat widget. Check its own ancestors only.
        parent = parents.get(field)
        while parent is not None:
            if re.search(FOREIGN, parent.get("resource-id", "").rsplit("/", 1)[-1], re.I):
                return screen
            parent = parents.get(parent)
        bounds = field.get("bounds", "")
        if (field.get("password") != "true" and center(bounds) and not re.search(FOREIGN, label, re.I)
                and re.search(CHAT, label, re.I)):
            value = "" if field.get("showing-hint-text") == "true" else field.get("text", "")
            screen.update(has_composer=True, composer_bounds=bounds, composer_id=field.get("resource-id", ""),
                          composer_focused=field.get("focused") == "true", composer_text=value,
                          send_bounds=sends[0] if sends else None)
    return screen


def folded(text: str) -> str:
    return re.sub(r"[\s\u200b-\u200d\ufeff]", "", unicodedata.normalize("NFKC", text).casefold())


def new_rows(before: Transcript, current: Transcript) -> list[list[str]] | None:
    """A lost or changed history cannot attribute an answer to this send."""
    previous, rows = before.get("turns"), current.get("turns")
    if previous is None or rows is None or rows[:len(previous)] != previous:
        return None
    return rows[len(previous):]


def reply(before: Transcript, current: Transcript, prompt: str) -> str | None:
    """Accept a completed assistant message paired with this exact outgoing turn."""
    if (not prompt.strip() or current.get("finished") is not True or current.get("busy")
            or not current.get("has_composer") or current.get("has_draft")):
        return None
    rows = new_rows(before, current)
    if not rows or len(rows) != 2 or rows[0] != ["user", prompt]:
        return None
    role, answer = rows[1]
    if role != "assistant" or not answer.strip() or answer.strip() == prompt.strip():
        return None
    return answer


class Reply:
    """Stability confirms a final message. It never establishes completion on its own."""

    def __init__(self, before: Transcript, prompt: str) -> None:
        self.before = before
        self.prompt = prompt
        self.acknowledged = False
        self.candidate = ""
        self.stable = 0

    def observe(self, snap: Transcript) -> tuple[str, str | None] | None:
        rows = new_rows(self.before, snap)
        if rows is None or len(rows) > 2:
            return "uncertain", None
        if not rows:
            return ("uncertain", None) if self.acknowledged else None
        if rows[0] != ["user", self.prompt] or (len(rows) == 2 and rows[1][0] != "assistant"):
            return "uncertain", None
        self.acknowledged = True
        answer = reply(self.before, snap, self.prompt)
        if answer is None:
            self.stable = 0
            return None
        self.stable = self.stable + 1 if self.candidate == answer else 1
        self.candidate = answer
        return ("completed", answer) if self.stable >= 3 else None
