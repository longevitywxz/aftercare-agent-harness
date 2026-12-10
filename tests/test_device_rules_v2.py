import pytest

from backend.agents.devices import explicit_topic, rank_references


def printer(**changes):
    return {"title": "设备工单", "description": "需要排查打印问题。", "deviceFamily": "printer",
            "deviceModel": "HL-L2460DW", "connectionType": "wifi", **changes}


@pytest.mark.parametrize(("code", "description", "topic", "source"), [
    ("JAM REAR", "屏幕出现错误提示。", "paper", "P6"),
    ("SIZE ERROR", "刚更换纸张。", "paper", "P6"),
    ("REPLACE TONER", "新的一张打印失败。", "supply", "P7"),
    ("", "屏幕显示纸张尺寸不匹配。", "paper", "P6"),
    ("TS-02", "换路由器后无法联网。", "wireless", "P2"),
])
def test_explicit_printer_signal_limits_the_catalog(code, description, topic, source):
    ticket = printer(errorCode=code, description=description)
    assert explicit_topic(ticket) == topic
    assert rank_references(ticket, topic)[0].id == source
    assert all(topic in ref.topics and ref.family == "printer" for ref in rank_references(ticket, topic))


def test_network_reference_excludes_wifi_only_docs_when_using_ethernet():
    ticket = printer(connectionType="ethernet", errorCode="TS-02", clientPlatform="windows")
    assert explicit_topic(ticket) is None
    assert [row.id for row in rank_references(ticket, "network")] == ["P3"]


def test_unknown_printer_model_has_no_applicable_references():
    assert rank_references(printer(deviceModel="HL-L2395DW"), "wireless") == []
