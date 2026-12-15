"""Trusted, local instructions. Routing uses confirmed device context only."""
import re
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "skills"
NETWORK = "printer-network-diagnosis"
PAPER = "printer-paper-diagnosis"
VIDEO = "tablet-playback-diagnosis"
NAMES = (NETWORK, PAPER, VIDEO)


def route(ticket, topic):
    if ticket["deviceFamily"] == "printer":
        if topic in ("network", "wireless", "driver"):
            return NETWORK
        if topic in ("paper", "supply"):
            return PAPER
    elif ticket["deviceFamily"] == "learning" and topic in ("network", "app"):
        text = ticket["description"].rsplit("更正：", 1)[-1]
        for clause in re.split(r"[，。！？,;；]", text):
            clause = re.sub(r"(?:没有|未|不再|没)(?:缓冲|卡顿|闪退|黑屏)", "", clause)
            media = any(word in clause for word in ("播放", "视频", "回放", "课程"))
            symptom = any(word in clause for word in ("缓冲", "卡", "失败", "打不开", "闪退", "黑屏"))
            if media and symptom:
                return VIDEO
    return None


def load(ticket, topic, mode):
    if mode == "off":
        return "", None
    selected = route(ticket, topic)
    names = NAMES if mode == "all" else ([selected] if selected else [])
    parts = []
    for name in names:
        body = (ROOT / name / "SKILL.md").read_text(encoding="utf-8")
        if not body.startswith("---\nname: " + name + "\n") or not 0 < len(body) <= 2000:
            raise ValueError("Invalid local skill")
        parts.append(body)
    content = "\n".join(parts)
    return content, {"type": "skill", "agent": "diagnostician", "status": "COMPLETED",
                     "selected": selected, "loaded": list(names), "chars": len(content),
                     "digest": sha256(content.encode()).hexdigest()}
