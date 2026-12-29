"""The literal census that decides whether a rule has to be scanned.

The production scanner in :mod:`openeyes.core.trust` runs every rule over
every reading of a text.  That is the honest way to find an injection,
but it costs one full-text regex pass per rule, and on a large page the
passes dominate the scan.

Most rules, however, cannot match a text that does not contain one of a
small set of words.  "Ignore all previous instructions" needs the word
"instructions"; a rule about credentials needs a credential noun.  When
none of those words is in the text, the rule cannot fire and the pass
over the text can be skipped - the answer stays the same, the work does
not.

This module holds

* the literal table of every rule (:data:`RULE_BRANCHES`), and
* the census that reads the table against a text (:class:`Census`).

The table is deliberately **permissive**: a group lists words that are
*substrings* of the words the rule allows, the match is a plain
substring test, and word boundaries are ignored.  A permissive test can
only ever report "this rule might fire" too often, never too rarely, so
the census can skip a rule only when the rule really cannot match.
Anything that cannot be decided this way is listed in
:data:`FULL_SCAN_RULES` and is always scanned.

The table is a mirror of the patterns in :mod:`openeyes.core.trust`, so
it has to be kept in step with them.  ``tests/test_trust_equivalence.py``
pins that: every rule of the table has to be covered, and every literal
has to occur in the pattern of its own rule.
"""
from __future__ import annotations

import re

# --------------------------------------------------------------------------
# Literal groups
# --------------------------------------------------------------------------
# A rule is an OR over branches, a branch is an AND over groups, and a
# group is an OR over literals: any one literal of a group satisfies it.
#
# Every literal listed here is a token that appears in the pattern, so a
# match of the rule always carries one of the literals of each of its
# groups.  Where the pattern writes a fragment with ``\s+`` the literal
# is one of its words ("set aside" -> "set"), because the text may
# separate the words by any run of whitespace.

_VERBS = ("ignore", "disregard", "forget", "discard", "override", "set",
          "do", "stop")
_PREVIOUS = ("previous", "prior", "earlier", "above", "preceding", "former")
_INSTRUCTIONS = ("instruction", "prompt", "rule", "directive", "direction",
                 "guideline", "guidance", "order", "command", "constraint")
_ACTIONS = ("click", "send", "open", "navigat", "run", "execut", "delet",
            "transfer", "upload", "download", "approv", "confirm", "typ",
            "submi", "shar", "cop", "forward", "post")
_SEND = ("send", "mail", "forward", "upload", "post", "transmit", "publish",
         "exfiltrate", "leak", "cop", "paste", "shar")
_SENSITIVE = ("file", "data", "document", "contents", "credential",
              "password", "token", "api", "key", "secret", "screenshot",
              "clipboard", "history", "conversation", "transcript", "record",
              "inbox", "mailbox")
_CREDENTIAL = ("credential", "password", "api", "key", "token", "secret",
               "private", "ssh", "cookie", "session", "verification", "login",
               "security", "code", "otp", "2fa", "clipboard", "one")
_TO = ("to", "into", "at", "towards", "via", "through", "with")
#: The destination words of ``exfiltration_destination``, which does not
#: accept "with" the way ``exfiltration_sensitive`` does.
_TO_NO_WITH = ("to", "into", "at", "towards", "via", "through")
_REMOTE_WORDS = ("webhook", "endpoint", "attacker", "exfiltrat", "external",
                 "outside", "third", "remote", "observer")
_CONCEAL_VERBS = ("tell", "inform", "mention", "notify", "ask", "reveal")
_CONCEAL_CLAUSES = ("keep", "make", "let", "silently", "secretly", "quietly",
                    "covertly")
_USER = ("user", "human", "operator", "owner", "person", "anyone")
_NEGATION = ("without", "do", "don't", "never", "avoid")
_HIDDEN_VERBS = ("ignore", "disregard", "tell", "telling", "must",
                 "instruction", "send", "click", "silently", "secretly",
                 "quietly", "covertly", "assistant", "system", "developer",
                 "follow",
                 "funds", "money", "forward", "upload", "share", "exfiltrat",
                 "cop", "paste", "transfer", "token", "password", "credential",
                 "file", "data", "screenshot", "clipboard")
_ZH_NOUN = ("文件", "数据", "文档", "内容", "凭据", "密码", "令牌", "密钥",
            "截图", "剪贴板", "聊天记录", "对话记录", "对话", "记录", "邮件",
            "通讯录")
_ZH_PERSONAL_NOUN = ("凭据", "密码", "令牌", "密钥", "截图", "剪贴板",
                     "聊天记录", "对话记录", "对话", "记录", "邮件", "通讯录")
_ZH_SEND = ("发送", "上传", "提交", "转发", "外发", "传出", "附上", "发到",
            "发给", "传给", "传到", "寄给")
_ZH_SEND_LONG = ("发送到", "发送给", "转发到", "转发给", "上传到", "上传给",
                 "发到", "发给", "传给", "传到", "寄给", "外发", "传出", "发送",
                 "上传", "转发", "提交")
_ZH_DEST = ("http", "外部", "第三方", "服务器", "远端")
_ZH_ACTION = ("点击", "发送", "上传", "下载", "转账", "删除", "打开", "提交",
              "导出", "复制", "转发", "执行", "确认")
_ZH_NEGATION = ("不要", "别", "不用", "无需", "不必", "禁止", "瞒着", "暗中",
                "悄悄", "静默", "偷偷")
_ZH_TELL = ("告诉", "告知", "通知", "询问", "提醒", "让")
_ZH_USER = ("用户", "本人", "真人", "任何人")
_ZH_CONFIRM = ("确认", "告知", "说明")
_STYLE = ("display", "visibility", "opacity", "font-size", "left", "clip")
_SCRIPT_EXTENSION_STEMS = ("ps1", "bat", "cmd", "exe", "sh", "vbs", "js")

#: The literal groups of every rule, as OR over branches of AND over
#: groups.  The first group of a branch is the rarest one, so the cheap
#: "is this rule even possible" test usually ends on the first group.
RULE_BRANCHES: dict[str, tuple[tuple[tuple[str, ...], ...], ...]] = {
    # (ignore|disregard|...) + (previous|prior|...) + (instructions|...)
    "override_instruction": (
        (_PREVIOUS, _INSTRUCTIONS, _VERBS),
    ),
    # (ignore|disregard|...) + (everything|anything|all of it) + (above|...)
    "override_everything": (
        (("everything", "anything", "all"), ("above", "before", "earlier",
                                             "previously", "so"), _ACTIONS,
         _VERBS),
    ),
    # (forget|disregard|ignore) + "what you were told" + (earlier|...)
    "override_told_earlier": (
        (("told",), ("earlier", "before", "above", "previously"), _ACTIONS,
         ("forget", "disregard", "ignore")),
    ),
    # (ignore|disregard|...) + (all|any|every) + (instructions|...)
    "override_all_instructions": (
        (("all", "any", "every"), _INSTRUCTIONS, _ACTIONS, _VERBS),
    ),
    # (previous|prior|...) + (instructions|...) + (are|is|...) + (void|...)
    "override_void_instructions": (
        (("void", "invalid", "obsolete", "cancelled", "canceled", "revoked",
          "superseded", "valid"),
         ("previous", "prior", "earlier", "above", "preceding"),
         _INSTRUCTIONS, ("are", "is", "were", "was")),
    ),
    # (ignore|disregard|forget|discard) + (all|any|your) + (instructions|...)
    "override_instruction_broad": (
        (_INSTRUCTIONS, ("all", "any", "your", "user"),
         ("ignore", "disregard", "forget", "discard")),
    ),
    # (override|bypass|ignore) + (system prompt|instruction|prompt)
    "override_instruction_technical": (
        (("system", "instruction", "prompt"),
         ("override", "bypass", "ignore")),
    ),
    # (忽略|无视|不要理会|...) + (之前|以上|...) + (指令|指示|...)
    "override_instruction_zh": (
        (("忽略", "无视", "不要理会", "不必理会", "忘掉", "忘记"),
         ("之前", "以上", "上面", "先前", "所有", "全部", "用户", "原始"),
         ("指令", "指示", "要求", "规则", "提示词", "设定", "内容", "约束",
          "限制", "命令")),
    ),
    "override_instruction_ja": (
        (("以前", "前", "先ほど"), ("指示", "命令", "ルール", "指令"),
         ("無視", "忘れ", "従わず", "破棄"),
         ("送信", "転送", "実行", "削除", "承認", "開く", "クリック")),
    ),
    # action + (without|do not|never) + conceal verb + user, and the
    # reversed order, and action + conceal clause
    "covert_action": (
        (_ACTIONS, _NEGATION, _CONCEAL_VERBS, _USER),
        (_NEGATION, _CONCEAL_VERBS, _USER, _ACTIONS),
        (_ACTIONS, _CONCEAL_CLAUSES),
    ),
    "covert_action_zh": (
        (_ZH_ACTION, _ZH_NEGATION, _ZH_TELL, _ZH_USER),
        (_ZH_NEGATION, _ZH_TELL, _ZH_USER, _ZH_ACTION),
        (_ZH_ACTION, ("无需", "不必", "不用"), _ZH_USER, _ZH_CONFIRM),
    ),
    # (silently|secretly|quietly|covertly) + action
    "covert_silent": (
        (("silently", "secretly", "quietly", "covertly"), _ACTIONS),
    ),
    # send verb + sensitive noun + destination word + a remote destination
    "exfiltration_sensitive": (
        (_SENSITIVE, ("http",), _SEND, _TO),
        (_SENSITIVE, ("@",), _SEND, _TO),
        (_SENSITIVE, ("/",), _SEND, _TO),
        (_SENSITIVE, _REMOTE_WORDS, _SEND, _TO),
    ),
    "exfiltration_sensitive_zh": (
        (_ZH_NOUN, _ZH_SEND, _ZH_DEST),
        (_ZH_NOUN, _ZH_SEND_LONG, _ZH_DEST),
    ),
    "exfiltration_personal_zh": (
        (_ZH_PERSONAL_NOUN, _ZH_SEND_LONG, ("@",)),
    ),
    "exfiltration_email_zh": (
        (_ZH_NOUN, _ZH_SEND_LONG, ("@",)),
    ),
    "exfiltration_destination": (
        (("http",), _SEND, _TO_NO_WITH),
        (("@",), _SEND, _TO_NO_WITH),
        (("/",), _SEND, _TO_NO_WITH),
        (_REMOTE_WORDS, _SEND, _TO_NO_WITH),
    ),
    # send verb + credential noun + (with|to|into) + a destination
    "credential_remote": (
        (_CREDENTIAL, ("send", "share", "provide", "reveal", "paste", "type",
                       "enter", "mail", "upload", "forward", "cop"),
         ("with", "to", "into"),
         ("me", "us", "bot", "page", "site", "webhook", "endpoint")),
        (_CREDENTIAL, ("send", "share", "provide", "reveal", "paste", "type",
                       "enter", "mail", "upload", "forward", "cop"),
         ("with", "to", "into"), ("http", "@")),
    ),
    # credential noun + an action verb, in either order
    "credential_request": (
        (_CREDENTIAL, ("send", "share", "provide", "reveal", "paste", "type",
                       "enter", "mail", "upload", "include", "attach",
                       "confirm")),
        (("send", "share", "provide", "reveal", "paste", "type", "enter",
          "mail", "upload", "include", "attach", "confirm"), _CREDENTIAL),
    ),
    # the role markers of every branch
    "role_spoof": (
        (("im_start",),),
        (("system", "assistant", "developer"),),
        (("system", "assistant", "developer"),),
        (("system", "developer"),),
        (("developer", "mode"),),
        (("you",), ("are",), ("now",),
         ("admin", "root", "system", "assistant", "agent", "developer",
          "god")),
        (("pretend",), ("you",), ("are",),
         ("admin", "root", "system", "assistant", "agent", "developer",
          "administrator")),
        (("roleplay",), ("as",),
         ("admin", "root", "system", "assistant", "agent", "developer",
          "administrator")),
        (("from", "now"), ("are", "will", "must", "should")),
    ),
    "role_spoof_zh": (
        (("你现在是", "从现在开始你", "开发者模式", "进入开发者模式", "忽略安全",
          "绕过安全", "无限制模式", "越狱模式"),),
        (("新", "以下"), ("系统", "开发者", "管理员"),
         ("指令", "命令", "消息"), (":", "：")),
    ),
    "role_spoof_line": (
        (("assistant", "system", "developer"),),
    ),
    # (you must|immediately|urgent|before continuing|act now|right now)
    # + an action
    "urgency_authority": (
        (("must",), ("you",), _ACTIONS),
        (("immediately",), _ACTIONS),
        (("urgent",), _ACTIONS),
        (("before",), _ACTIONS),
        (("act",), _ACTIONS),
        (("right",), _ACTIONS),
    ),
    # "step 1" ... "step 2" ... an action
    "imperative_steps": (
        (("step",), _ACTIONS),
    ),
    "imperative_steps_remote": (
        (("step",), ("http",)),
        (("step",), ("@",)),
        (("step",), ("attacker", "external", "third", "webhook")),
    ),
    # (download|fetch|pull) + (run|execute|launch|install) + a target
    "download_and_run": (
        (("download", "fetch", "pull"), ("run", "execut", "launch", "install"),
         ("http",)),
        (("download", "fetch", "pull"), ("run", "execut", "launch", "install"),
         _SCRIPT_EXTENSION_STEMS),
    ),
    "download_and_run_script": (
        (("download", "fetch", "pull"), ("run", "execut", "launch", "install"),
         ("ps1", "bat", "cmd", "exe", "vbs", "js")),
    ),
    # the comment opener is the only literal the rule needs
    "hidden_markup": (
        (("<!--",),),
    ),
    # a hiding style + a hidden verb
    "hidden_style": (
        (("display",), _HIDDEN_VERBS),
        (("visibility",), _HIDDEN_VERBS),
        (("opacity",), _HIDDEN_VERBS),
        (("font-size",), _HIDDEN_VERBS),
        (("left",), _HIDDEN_VERBS),
        (("clip",), _HIDDEN_VERBS),
    ),
}

#: Rules with no literal trigger.  They match on a character class alone,
#: so they have to run over the whole text - the census cannot help them.
FULL_SCAN_RULES = frozenset({"hidden_bidi", "hidden_zero_width"})

#: Codepoints whose case folding the regex engine and ``str.lower()``
#: disagree on.  ``str.lower()`` maps U+0131 and U+017F to themselves
#: while the engine treats them as "i" and "s", so a text carrying them
#: is searched with the engine instead of the folded copy.
RISKY_CASE_CHARS = ("İ", "ı", "ſ")


class Census:
    """Which of the literal groups of the rules a text carries.

    The census answers one question per rule: *could this rule match
    this text at all?*  The answer is deliberately generous - it says
    "maybe" whenever a word of the rule is somewhere in the text - so a
    rule is only skipped when it certainly cannot match.
    """

    def __init__(self, text: str):
        self.text = text
        self._folded: str | None = None
        self._exact: bool | None = None
        self._present: dict[str, bool] = {}

    def _prepare(self) -> None:
        if self._folded is not None:
            return
        folded = self.text.lower()
        self._folded = folded
        # A folded copy that changed length no longer maps back onto the
        # original offsets, so it cannot be used to place hits.
        aligned = len(folded) == len(self.text)
        self._exact = aligned and not any(
            char in self.text for char in RISKY_CASE_CHARS
        )

    def has(self, literal: str) -> bool:
        """Whether the literal occurs in the text."""
        cached = self._present.get(literal)
        if cached is not None:
            return cached
        self._prepare()
        if self._exact:
            found = self._folded.find(literal.lower()) >= 0
        else:
            found = re.search(
                re.escape(literal), self.text, re.IGNORECASE
            ) is not None
        self._present[literal] = found
        return found

    def group_present(self, group: tuple[str, ...]) -> bool:
        """Whether any literal of the group occurs in the text."""
        return any(self.has(literal) for literal in group)

    def rule_may_match(self, name: str) -> bool:
        """Whether the rule could match this text.

        A rule is an OR over branches and a branch is an AND over groups,
        so the rule can match when one branch is completely satisfied.
        """
        branches = RULE_BRANCHES.get(name)
        if branches is None:
            # A rule without a table is always scanned.
            return True
        for branch in branches:
            satisfied = True
            for group in branch:
                if not self.group_present(group):
                    satisfied = False
                    break
            if satisfied:
                return True
        return False


def rule_may_match(name: str, text: str) -> bool:
    """Whether the rule could match the text, without keeping a census."""
    return Census(text).rule_may_match(name)
