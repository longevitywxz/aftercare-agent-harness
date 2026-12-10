"""Device boundaries and small, reviewed troubleshooting excerpts."""

from dataclasses import asdict, dataclass
import hashlib
import json
import re

from ..contracts import Problem


PRINTER_MODELS = frozenset({"HLL2460DW", "HLL2460DWXL"})
LEARNING_TOPICS = ("app", "network", "account", "hardware", "unknown")
PRINTER_TOPICS = ("wireless", "network", "driver", "paper", "supply", "unknown")
TOPIC_CATEGORY = {
    "app": "APP", "network": "NETWORK", "account": "ACCOUNT", "hardware": "HARDWARE",
    "wireless": "NETWORK", "driver": "APP", "paper": "HARDWARE", "supply": "HARDWARE",
    "unknown": "UNKNOWN",
}
APP_CLUES = ("拍照", "闪退", "白屏", "相册", "应用崩溃", "答疑应用", "返回桌面")
_APP_FAILURE = r"闪退|白屏|(?:应用)?崩溃|(?:返回|回到)桌面"
_NEGATED_APP_FAILURE = re.compile(
    r"(?<!不是)(?<!并非)(?:没有|没|并未|未曾|未|不再)"
    r"(?:再次|明显|再)?(?:出现|发生|发现|看到)?(?:应用|软件)?(?:" + _APP_FAILURE + r")"
)
_SHARED_NETWORK = re.compile(
    r"(?<!不在)(?<!并非)(?:当前|同一(?:个)?|同个|相同的?|同样的|这个|该)\s*"
    r"(?:wi[ -]?fi|无线网络|网络|热点)", re.I
)
_MULTIPLE_DEVICES = re.compile(r"所有设备|多个设备|多台(?:设备)?|[两二三四2-9]台(?:设备)?|其他设备|不同设备")
_PLAYBACK_PROBLEM = re.compile(r"缓冲|卡住|卡顿|播放失败|播不动|加载不(?:出|了)")
BR = "https://support.brother.com/g/s/id/htmldoc/printer/cv_hll2460dw/use/html/"


@dataclass(frozen=True)
class Reference:
    id: str
    family: str
    title: str
    topics: tuple[str, ...]
    action: str
    url: str | None = None
    connection: str | None = None
    code: str | None = None
    release: str = "2026-12-03"

    def fingerprint(self):
        return hashlib.sha256(json.dumps(asdict(self), ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    def public(self):
        return {
            "id": self.id, "title": self.title, "release": self.release, "url": self.url,
            "family": self.family, "hash": self.fingerprint(), "action": self.action,
        }


REFERENCES = (
    Reference("L1", "learning", "学习机应用异常教学 SOP", ("app",),
              "记录应用版本和具体复现步骤，核对是否只在该应用出现，再按应用支持流程处理。"),
    Reference("L2", "learning", "学习机课程网络教学 SOP", ("network",),
              "对比同一网络下其他设备的播放情况，并核对切换网络后是否仍然卡顿。"),
    Reference("L3", "learning", "学习机账号教学 SOP", ("account",),
              "记录登录界面提示和发生时机，由账号支持组核实，不索取密码或验证码。"),
    Reference("L4", "learning", "学习机设备异常教学 SOP", ("hardware",),
              "记录设备异常发生的条件，停止进一步自行排查，由人工硬件支持核实。"),
    Reference("P1", "printer", "Brother WLAN 报告", ("wireless", "network"),
              "打印 WLAN 报告并记录连接状态和报告里的错误码，再按实际报告排查。",
              BR + "GUID-144223A0-16D3-4E47-B95E-28CF6C4DA2A9_1.html", "wifi"),
    Reference("P2", "printer", "Brother 无线报告 TS-02", ("wireless",),
              "根据 TS-02 核对无线接入点是否开启，以及打印机能否发现目标无线网络。",
              BR + "GUID-6D85BAD0-9AC8-42B2-9B96-D5737AAA5FFB_1.html", "wifi", "TS-02"),
    Reference("P3", "printer", "Brother 网络配置报告", ("network", "driver"),
              "打印网络配置报告，记录打印机的 IP 地址和连接状态，便于核对客户端设置。",
              BR + "GUID-44BEFA90-16C6-48A6-8A51-4A2D1A14D01F_1.html"),
    Reference("P4", "printer", "Brother Windows 无法无线打印", ("driver", "network"),
              "在 Windows 客户端核对打印机状态和所选打印设备，再核对电脑和打印机的连接。",
              "https://support.brother.com/g/b/sp/faqend.aspx?c=au&faqid=faq00100428_014&lang=en&prod=hll2460dw_us_as",
              "wifi", "WINDOWS"),
    Reference("P5", "printer", "Brother Mac 无法无线打印", ("driver", "network"),
              "从 Mac 侧核查网络连通和可发现性，并区分打印机是否已经加入目标网络。",
              "https://support.brother.com/g/b/sp/faqend.aspx?c=us&faqid=faq00100426_015&lang=en&prod=hll2460dw_us_as",
              "wifi", "MAC"),
    Reference("P6", "printer", "Brother 卡纸与纸张提示", ("paper",),
              "记录屏幕上的卡纸位置或纸张尺寸提示，按同型号手册对应条目处理。",
              BR + "GUID-D508418E-CC5B-42EE-8001-EFFA0AFD6A51_1.html"),
    Reference("P7", "printer", "Brother 耗材和维护提示", ("supply",),
              "核对屏幕提示是耗材即将用尽还是需要更换，再按同型号维护条目确认。",
              BR + "GUID-D508418E-CC5B-42EE-8001-EFFA0AFD6A51_1.html"),
)
CATALOG = {item.id: item for item in REFERENCES}


def model_key(value):
    return re.sub(r"[^A-Z0-9]", "", (value or "").upper()).removeprefix("BROTHER")


def scope(ticket):
    return ticket.get("deviceFamily") or "learning"


def learning_observations(ticket, *, include_title=False):
    _, corrected, latest = ticket["description"].rpartition("更正：")
    if include_title and not corrected:
        latest = ticket["title"] + "。" + latest
    return _NEGATED_APP_FAILURE.sub(" ", latest)


def missing_fields(ticket):
    required = ["deviceModel", "description"]
    if scope(ticket) == "printer":
        required.append("connectionType")
    elif (any(word in learning_observations(ticket) for word in APP_CLUES)
          and explicit_topic(ticket) != "network"):
        required.append("softwareVersion")
    return [field for field in required if not str(ticket.get(field) or "").strip()]


def explicit_topic(ticket):
    """Only override the model when structured input or recent symptoms are explicit."""
    if scope(ticket) == "printer":
        text = ticket["description"].rsplit("更正：", 1)[-1]
        code = (ticket.get("errorCode") or "").strip().upper()
        if ticket.get("connectionType") == "wifi" and re.fullmatch(r"TS-\d{2}", code):
            return "wireless"
        if re.fullmatch(r"JAM(?:[ -](?:TRAY|REAR|INSIDE|2-SIDED))?|SIZE ERROR", code):
            return "paper"
        if code in {"TONER LOW", "REPLACE TONER", "NO TONER", "TONER ENDED"}:
            return "supply"
        if re.search(r"(?:显示|提示|报错)[：:\s]*(?:卡纸|纸张尺寸不匹配)", text):
            return "paper"
        if re.search(r"\b(?:TONER LOW|REPLACE TONER|NO TONER)\b", text, flags=re.IGNORECASE):
            return "supply"
        return None
    text = learning_observations(ticket)
    if any(word in text for word in ("异响", "焦味", "异常发热", "充电指示异常")):
        return "hardware"
    app = re.search(_APP_FAILURE, text)
    shared_network = any(
        _MULTIPLE_DEVICES.search(clause) and _SHARED_NETWORK.search(clause) and _PLAYBACK_PROBLEM.search(clause)
        for clause in re.split(r"[，,；;。！？!?\n]", text)
    )
    if shared_network and not app:
        return "network"
    if app and not shared_network:
        return "app"
    return None


def supported(ticket):
    return scope(ticket) == "learning" or (
        model_key(ticket.get("deviceModel")) in PRINTER_MODELS
        and ticket.get("connectionType") in {"wifi", "ethernet"}
    )


def allowed(ticket, reference):
    if reference.family != scope(ticket) or not supported(ticket):
        return False
    if reference.connection and ticket.get("connectionType") != reference.connection:
        return False
    if reference.code in {"WINDOWS", "MAC"}:
        return ticket.get("clientPlatform") == reference.code.lower()
    if reference.code:
        code = (ticket.get("errorCode") or "").upper().replace(" ", "")
        return code == reference.code
    return True


def verify_references(ticket, refs):
    for ref in refs:
        actual = CATALOG.get(ref.get("id"))
        if not actual or not allowed(ticket, actual) or ref != actual.public():
            raise Problem("InapplicableSource", "工单型号、资料范围或手册版本不匹配。", 409)


def rank_references(ticket, topic=None, *, scoped=True):
    """Rank lexical matches. Device and issue filters apply before ranking in production."""
    description = ticket["description"].rsplit("更正：", 1)[-1]
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", (ticket["title"] + description).lower())
    tokens = {text[i:i+2] for i in range(len(text)-1)}

    def score(ref):
        name = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", (ref.title + ref.action).lower())
        words = {name[i:i+2] for i in range(len(name)-1)}
        return len(tokens & words)

    pool = [ref for ref in REFERENCES if not scoped or
            (allowed(ticket, ref) and (topic in {None, "unknown"} or topic in ref.topics))]
    return sorted(pool, key=lambda ref: (-int(scoped and bool(ref.code)), -score(ref), ref.id))


def catalog_signature():
    source_hashes = "".join(item.fingerprint() for item in REFERENCES)
    return hashlib.sha256(source_hashes.encode()).hexdigest()
