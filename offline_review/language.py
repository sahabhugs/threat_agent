import json
import re
import unicodedata
from dataclasses import dataclass
from threading import Lock
from typing import Optional
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


TARGET = re.compile(
    r"(?<![A-Za-z0-9_-])(?:[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)+|[A-Za-z]+\d+[A-Za-z0-9]*)(?![A-Za-z0-9_-])"
)
DATE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?")
CHANGE = re.compile(r"建议|人工复核|改为|改成|改到|修改|调为|调到|调整|降为|升为|设为")
SCORE_CHANGE = re.compile(
    r"(?:修改|调整|更改|改动|建议)?\s*(?:分数|评分|得分|分值|score)\s*(?:也|同时)?"
    r"\s*(?:修改|改|调整|调|设|变更)?(?:为|成|到|至|=|:)\s*([^\s,;。!?]*)", re.I,
)
REASON_PREFIX = re.compile(r"(?:复核理由|理由)\s*(?:[:：]|[是为](?!\s*(?:什么|啥|哪)))\s*|因为\s*")
REASON_QUESTION = re.compile(
    r"为什么|为何|为啥|怎么判|如何评|怎么评|(?:原因|依据|理由)(?:是)?(?:什么|啥|哪)|"
    r"(?:查看|解释|说说|展示).{0,8}(?:原因|依据|理由)"
)
LEVEL_QUESTION = re.compile(
    r"(?:什么|哪个|哪种)(?:威胁)?(?:等级|级别)|"
    r"(?:等级|级别)(?:到底|现在|目前)?(?:是|为)?(?:什么|多少|哪|几)|"
    r"哪一级|几级|多少级|(?:查[看询]?|展示|告诉我).{0,12}(?:等级|级别)"
)
IDENTIFIER = r"(?:(?<![a-z])id(?![a-z])|编号|标识)"
EXPLICIT_ID = re.compile(rf"{IDENTIFIER}\s*[:是为]?\s*([A-Za-z0-9_-]+)", re.I)
TARGET_ID_QUESTION = re.compile(
    rf"{IDENTIFIER}\s*(?:(?:分别|各自)\s*)?(?:是|为)?\s*(?:什么|啥|哪些|哪个|多少)|"
    rf"(?:列出|列一下|告诉我|查看|查询|给我|哪些).{{0,14}}{IDENTIFIER}",
    re.I,
)
RECORD_ID_REFERENCE = re.compile(rf"记录(?:的)?\s*{IDENTIFIER}", re.I)
RECORD_LIST_QUESTION = re.compile(
    r"(?:哪些|哪几|多少|几个|几条|有(?:过)?什么).{0,12}(?:目标|评估记录|历史记录)|"
    r"(?:列出|列一下|展示|查看|查询|查一下).{0,20}"
    r"(?:评估记录|历史记录|记录列表|目标列表|已有目标|所有目标|全部目标)|"
    r"(?:目标|评估记录|历史记录).{0,8}(?:有哪些|有几个|有几条|有多少)"
)
LEVEL_VALUE = r"[1-5]"
GRADE = re.compile(
    rf"(?:改(?:为|成|到)|调(?:整)?(?:为|至|到)|[降升设]为|建议(?:等级)?(?:为|是)?|"
    rf"等级(?:改为|改成|为|是))\s*({LEVEL_VALUE})\s*级?(?=$|[\s,。!?；;])",
    re.I,
)
BARE_GRADE = re.compile(rf"\s*({LEVEL_VALUE})\s*级?\s*[。.!！]?\s*")


@dataclass(frozen=True)
class Parsed:
    intent: str
    target_ids: tuple
    evaluated_at: Optional[str]
    page_reference: bool
    conversation_reference: bool
    all_targets: bool
    level: Optional[str]
    note: Optional[str]
    selector_only: bool
    score: Optional[float]


def parse(message, known_target_ids=()):
    note_marker = REASON_PREFIX.search(message)
    # Extract record identifiers and values from the command, not from the annotation.
    prefix = message[:note_marker.start()] if note_marker else message
    command = unicodedata.normalize("NFKC", prefix).rstrip(" ,;。")
    command = re.sub(r"(?<![A-Za-z0-9_-])T\s*-\s*(?=\d)", "T-", command, flags=re.I)
    folded = command.casefold()
    known = tuple(dict.fromkeys(
        target_id for target_id in known_target_ids
        if target_id.casefold() in folded
        and re.search(rf"(?<![A-Za-z0-9_-]){re.escape(target_id)}(?![A-Za-z0-9_-])", command, re.I)
    ))
    scores = SCORE_CHANGE.findall(command)
    score = None
    if len(scores) == 1 and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?分?", scores[0]):
        score = float(scores[0].rstrip("分"))
    grade_command = SCORE_CHANGE.sub("", command)
    grade = GRADE.search(grade_command) or BARE_GRADE.fullmatch(grade_command)
    level = grade.group(1) if grade else None
    remainder = DATE.sub("", command)
    for target_id in known:
        remainder = re.sub(rf"(?<![A-Za-z0-9_-]){re.escape(target_id)}(?![A-Za-z0-9_-])",
                           "", remainder, flags=re.I)
    explicit_ids = EXPLICIT_ID.findall(remainder)
    generic_ids = [candidate for candidate in TARGET.findall(remainder) if not re.search(
        rf"{re.escape(candidate)}\s*(?:这个)?(?:字段值|取值)", command, re.I)]
    identifiers = explicit_ids + ([] if known or explicit_ids else generic_ids[:1])
    remainder = TARGET.sub("", remainder).strip(" ,;。?")
    if re.fullmatch(r"(?:请|查看|生成|显示|查询|汇总|请给我)*(?:我的|本人|全部|全局)?"
                    r"(?:历史记录|评估记录|历史|复核记录|复核|评估|记录)?(?:统计|摘要|统计摘要|统计数据|汇总)", remainder):
        intent = "statistics"
    elif re.search(r"复核历史|历史复核建议|我的复核记录", command) and not REASON_PREFIX.search(message):
        intent = "history"
    elif scores and (score is None or score > 100 or (not level and "等级" in grade_command)):
        intent = "invalid_proposal"
    elif scores or CHANGE.search(command):
        intent = "propose"
    elif REASON_QUESTION.search(command) or re.fullmatch(r"(?:评估)?(?:原因|依据|理由)[?？]?", command):
        intent = "reason"
    elif LEVEL_QUESTION.search(command) or re.fullmatch(
            r"(?:目标\s*)?(?:的\s*)?(?:威胁)?(?:等级|级别)", remainder):
        intent = "level"
    elif not RECORD_ID_REFERENCE.search(command) and (
            (TARGET_ID_QUESTION.search(command) and not re.search(r"防区编号|计划编号", command))
            or re.fullmatch(rf"(?:目标(?:的)?\s*)?{IDENTIFIER}", remainder, re.I)):
        intent = "target_ids"
    elif RECORD_LIST_QUESTION.search(command) or re.fullmatch(
            r"(?:的\s*)?(?:评估记录|历史记录|记录列表|目标列表|已有目标|列出目标)", remainder):
        intent = "records"
    else:
        intent = "unknown"
    note = None
    if note_marker and (not prefix.strip() or intent == "propose") and not message.endswith(("?", "？", "吗", "呢")):
        note = message[note_marker.end():].strip()
    date = DATE.search(command)
    targets = tuple(dict.fromkeys((*known, *identifiers)))
    return Parsed(
        intent=intent,
        target_ids=targets,
        evaluated_at=date.group().replace(" ", "T") if date else None,
        page_reference=bool(re.search(r"(?:这个|该|此)目标|(?:这条|该条|该|当前)记录|当前页面|页面上", command)),
        conversation_reference=bool(re.search(r"(?<![A-Za-z])它(?![A-Za-z])|刚才那条|上一条|刚才的记录", command)),
        all_targets=bool(re.search(r"(?:所有|全部).{0,6}目标", command)),
        level=level,
        note=note or None,
        selector_only=bool(targets or date) and not remainder,
        score=score,
    )


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        raise ValueError("模型地址返回了重定向")


def model_messages(message, summary):
    if summary:
        return [
            {"role": "system", "content": (
                "请将用户提供的统计短语串成中文摘要。原样保留每个短语各一次，"
                "只可添加标点和连接词（其中、共、目前、累计、本人、已、以及），不作推断。"
            )},
            {"role": "user", "content": message},
        ]
    return [
        {"role": "system", "content": (
            "Classify the user's message for an assessment record review UI. "
            "Return one token only: level (asks for the stored label), "
            "reason (asks why), propose (suggests an annotation), "
            "records (lists available targets or evaluation records), "
            "review_count (counts my confirmed review suggestions), or unknown. "
            "Do not answer the message."
        )},
        {"role": "user", "content": message},
    ]


def gguf_classifier(path):
    from llama_cpp import Llama

    model = Llama(model_path=str(path.resolve()), n_ctx=4096, n_threads=6, n_gpu_layers=0, verbose=False)
    inference_lock = Lock()

    def classify(message, *, summary=False):
        try:
            # A single model instance shares its context across inference calls.
            with inference_lock:
                result = model.create_chat_completion(
                    messages=model_messages(message, summary), max_tokens=160 if summary else 12, temperature=0,
                )
            return result["choices"][0]["message"]["content"].strip().lower()
        except (RuntimeError, OSError, KeyError, IndexError, ValueError, TypeError, AttributeError) as error:
            raise ModelUnavailable from error

    return classify


def local_classifier(url, model_id):
    address = urlsplit(url)
    if (address.scheme != "http" or address.hostname not in ("127.0.0.1", "::1")
            or address.username is not None or address.path != "/v1/chat/completions"
            or address.query or address.fragment):
        raise ValueError("模型地址须为本机回环的 HTTP /v1/chat/completions")
    opener = build_opener(ProxyHandler({}), NoRedirect())

    def classify(message, *, summary=False):
        request = Request(url, method="POST", headers={"Content-Type": "application/json"},
                          data=json.dumps({
                              "model": model_id, "max_tokens": 160 if summary else 12, "temperature": 0,
                              "messages": model_messages(message, summary),
                          }).encode("utf-8"))
        try:
            with opener.open(request, timeout=5) as response:
                data = json.loads(response.read(16_385))
            return data["choices"][0]["message"]["content"].strip().lower()
        except URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise TimeoutError from error
            raise ModelUnavailable from error
        except TimeoutError:
            raise
        except (OSError, KeyError, IndexError, ValueError, TypeError, AttributeError) as error:
            raise ModelUnavailable from error

    return classify


class ModelUnavailable(RuntimeError):
    pass
