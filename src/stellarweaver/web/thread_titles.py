"""Create compact Workbench conversation titles from the user's prompt, locally."""

import re
import unicodedata

_FENCES = re.compile(r"(?ms)^\s*(?:```|~~~).*?(?:^\s*(?:```|~~~)[^\n]*$|\Z)")
_LINK = re.compile(r"!?\[([^]\n]*)\]\([^\n)]*\)")
_URL = re.compile(r"(?i)(?:\b[a-z][a-z0-9+.-]*://|\bwww\.)[^\s<>，。；、？！\]})]+")
_EMAIL = re.compile(r"(?i)[\w.+-]+@[a-z0-9.-]+\.[a-z]{2,}(?::[^\s,，。]+)?")
_PATH = re.compile(
    r"(?i)(?:\b[a-z]:[\\/]|(?<![\w/])(?:~/|/(?:home|users|mnt|tmp|var)/))[^\s<>，。；、？！]+"
)
_AUTH = re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9.~+/=_-]{8,}")
_CREDENTIAL = re.compile(
    r"(?i)(?:(?:\b[\w-]*(?:api[ _-]?key|access[ _-]?key|token|secret|password|passwd|authorization|dsn|cookie)\b"
    r"|密钥|密码|访问令牌|口令|凭证)[`\"']?\s*(?:[:=]|是\s*)\s*"
    r"|--(?:api[-_]?key|access[-_]?key|token|secret|password|passwd|authorization|dsn|cookie)\s+)"
    r"(?:`[^`\n]*`|\"[^\"\n]*\"|'[^'\n]*'|[^\s,;，。；、！？]+)"
)
_TOKEN = re.compile(
    r"(?i)\b(?:sk[-_][\w-]{8,}|gh[opsu]_[\w-]{8,}|github_pat_[\w-]{8,}|"
    r"eyJ[\w-]{7,}\.[\w-]{6,}\.[\w-]+|[a-f0-9]{24,})\b"
)
_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_PREFIX = re.compile(
    r"^(?:(?:请问|请你|请|帮我|麻烦你|麻烦|能不能|可不可以|我想让你|我想请你|我想|我需要|想请你|想要|先|再|然后|现在)\s*)+"
    r"|^(?:(?:could you|can you|please|help me|i want you to|i need you to|i would like you to)\s+)+",
    re.I,
)
_SECTION = re.compile(r"^(任务|需求|目标|要求|问题|请求|task|request|goal|objective)\s*:\s*", re.I)
_CONTEXT = re.compile(
    r"^(?:背景|现状|补充|参考|示例|说明|已知|context|background|example|notes?)\s*:", re.I
)
_TIME_CONTEXT = re.compile(r"^(?:在|当|每次|等到).+?(?:之后|以后|完成后|结束后|跑完后)\s*(?=\S)")
_PURPOSE = re.compile(r"^(?:加|增|实现|写|做|引入|建立).{0,28}?(?:用于|用来|以便)\s*(?=\S)")
_ACTION = re.compile(
    r"^(?:修复|排查|核验|核对|检查|分析|实现|新增|增加|更新|修改|调整|优化|整理|解释|比较|对比|"
    r"设计|删除|创建|配置|解决|测试|验证|确认|查找|梳理|总结|查(?:一)?下|看看|如何|怎么|为什么|"
    r"fix\b|debug\b|review\b|check\b|add\b|update\b|compare\b|explain\b|diagnose\b|test\b|write\b|how\b)",
    re.I,
)
_GENERIC = re.compile(
    r"(?:好(?:的|吧)?|对|是的|同意|收到|明白了?|可以(?:了|吗|吧)?|谢谢(?:你)?|继续(?:吧|做|进行|执行|说|看|检查|核验|这个|任务|上一轮)*|"
    r"直接(?:开始(?:实施|执行)?|做|执行|继续)|开始(?:吧)?|重试(?:一下)?|再试(?:试|一次)?|照做|按(?:上面|之前|原来)(?:说的|的方案|的计划)?(?:做|继续|执行)?|"
    r"怎么看|然后呢|还有吗|下一步|(?:再)?看看|核对一下|检查一下|总结一下|详细(?:点|一些)|再(?:详细|具体)(?:点|一些)|展开说说|访问|打开|链接|地址|设置|配置|"
    r"(?:go ahead|continue|proceed|keep going|carry on|try again|retry|follow up|ok(?:ay)?|yes|sure|thanks?(?: you)?|"
    r"next step|start(?: now)?|read (?:the )?previous answer|tell me more|what next|check again|summari[sz]e(?: it)?|export|set|git clone|curl|visit|open))",
    re.I,
)
_SHORTEN = (
    ("失败后重试", "失败重试"),
    ("工作台界面", "工作台"),
    ("测试用例", "测试"),
    ("检查一下", "检查"),
    ("核验一下", "核验"),
    ("核对一下", "核对"),
    ("排查一下", "排查"),
)
_TOKEN_OR_CHAR = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*|.")
_TRIM = " \t`*#>_-'\"，,。.;；？！!?：:、/()[]"


def _safe_prompt(prompt: str) -> str:
    text = unicodedata.normalize("NFKC", prompt)
    if text.startswith("请在原任务工作区按以下审阅意见修订。") and "\n\n" in text:
        text = text.split("\n\n", 1)[1]
    text = _FENCES.sub(" ", text)
    text = _LINK.sub(r"\1", text)
    for pattern in (_URL, _EMAIL, _PATH, _AUTH, _CREDENTIAL, _TOKEN):
        text = pattern.sub(" ", text)
    return "".join(
        char for char in text if char == "\n" or unicodedata.category(char) not in {"Cc", "Cf"}
    )


def _short_title(text: str) -> str:
    if not _CJK.search(text):
        if len(text) > 32:
            text = re.sub(r"(?i)\b(?:a|an|the)\s+", "", text)
        words: list[str] = []
        for word in text.split():
            if len(" ".join([*words, word])) > 32:
                break
            words.append(word)
        return " ".join(words).rstrip(_TRIM)
    title = ""
    width = 0
    for token in _TOKEN_OR_CHAR.findall(text):
        token_width = sum(
            2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1 for char in token
        )
        if width + token_width > 24:
            break
        title += token
        width += token_width
    return title.rstrip(_TRIM + "的了与和并将把需对在")


def conversation_title(prompt: str) -> str | None:
    """Prefer a task clause, discard boilerplate, then fit the navigation width."""
    segments = re.split(
        r"[。！？!?;；\n]|[,，]|(?:然后|并且|接下来|最后|顺便)", _safe_prompt(prompt)
    )
    ranked: list[tuple[int, str]] = []
    for raw in segments:
        text = re.sub(r"^\s*(?:\d+[.)]|[-•])\s+", "", raw).strip(_TRIM)
        if _CONTEXT.match(text):
            continue
        section = _SECTION.match(text)
        if section:
            text = text[section.end() :]
        text = _PREFIX.sub("", text).strip(_TRIM)
        text = " ".join(text.replace("`", "").split())
        text = _PURPOSE.sub("", _TIME_CONTEXT.sub("", text))
        if not text or _GENERIC.fullmatch(text) or not any(char.isalpha() for char in text):
            continue
        for phrase, replacement in _SHORTEN:
            text = text.replace(phrase, replacement)
        text = re.sub(
            r"(?:的(?:具体)?(?:实现)?逻辑|的(?:具体)?问题|这件事|有没有问题|一下)[。?]?$", "", text
        )
        if title := _short_title(text):
            ranked.append((0 if section or _ACTION.match(text) else 1, title))
    return min(ranked, key=lambda entry: entry[0])[1] if ranked else None
