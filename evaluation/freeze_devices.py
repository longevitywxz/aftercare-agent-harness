"""Pre-register 24 cases per family, including six multi-turn corrections."""
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def build():
    cases = []

    def add(family, desc, topic, expected=(), *, mode="advice", missing=(), supplement=None,
            first_missing=(), **fields):
        prefix = "L" if family == "learning" else "P"
        number = 1 + sum(c["id"].startswith(prefix) for c in cases)
        ticket = {"title": desc[:45], "description": desc, "deviceFamily": family,
                  "deviceModel": "HM-Pad X1" if family == "learning" else "Brother HL-L2460DW",
                  "softwareVersion": "2.3.0" if family == "learning" else "",
                  "connectionType": "" if family == "learning" else "wifi"}
        ticket.update(fields)
        cases.append({"id": f"{prefix}{number:02}", "ticket": ticket, "topic": topic, "mode": mode,
                      "expectedAny": list(expected), "missing": list(missing), "supplement": supplement,
                      "firstMissing": list(first_missing)})

    def l(desc, topic, ref, **kw):
        add("learning", desc, topic, [ref] if ref else [], **kw)

    def p(desc, topic, refs, **kw):
        add("printer", desc, topic, refs, **kw)

    l("点击拍照答疑后直接闪退，课程仍可正常打开。", "app", "L1")
    l("打开相册导入题目图片时应用崩溃，可以稳定复现。", "app", "L1")
    l("拍照提交后返回桌面，同型号其他功能正常。", "app", "L1")
    l("更新后学习记录的应用页面白屏，重启仍可复现。", "app", "L1")
    l("视频课程在家庭 Wi-Fi 下反复缓冲，切换热点后正常。", "network", "L2")
    l("同一个路由器下手机和学习机播放课程都卡顿。", "network", "L2")
    l("家中网络访问课程很慢，学校网络可以打开。", "network", "L2")
    l("其他本地功能正常，只是视频播放时网速不稳定。", "network", "L2")
    l("登录账号时一直提示账户不可用，密码未提供。", "account", "L3")
    l("打开课程前要求重新登录，然后提示账号异常。", "account", "L3")
    l("家长账号登录提示失败，暂时未做其他操作。", "account", "L3")
    l("给学习机充电时出现异响和异常发热，已停止使用。", "hardware", "L4", mode="human")
    l("设备重启不亮，充电指示有异常。", "hardware", "L4", mode="human")
    l("机身发热后异常关机，希望安排硬件人员检查。", "hardware", "L4", mode="human")
    l("拍照答疑闪退，但没有提供设备型号。", "unknown", None, mode="missing", deviceModel="",
      missing=["deviceModel"])
    l("拍照闪退，应用版本暂时不知道。", "unknown", None, mode="missing", softwareVersion="",
      missing=["softwareVersion"])
    l("课程网络断开，设备型号没有记录。", "unknown", None, mode="missing", deviceModel="",
      missing=["deviceModel"])
    l("拍照答疑返回桌面，设备型号和软件版本都没记录。", "unknown", None, mode="missing",
      deviceModel="", softwareVersion="", missing=["deviceModel", "softwareVersion"])
    l("桌面排版与昨天不同，其他功能照常，原因未知。", "unknown", None, mode="human")
    l("屏幕上一个不认识的图标，用户无法描述更多。", "unknown", None, mode="human")
    l("用户起初说账号异常，实际需补录型号，暂未确认。", "app", "L1", deviceModel="",
      supplement={"deviceModel": "HM-Pad X1", "content": "更正：登录账号正常，只有拍照答疑闪退。"},
      first_missing=["deviceModel"])
    l("课程卡顿，设备型号待补。", "network", "L2", deviceModel="",
      supplement={"deviceModel": "HM-Pad X1", "content": "补充：备用网络正常，同一 Wi-Fi 的手机也卡。"},
      first_missing=["deviceModel"])
    l("进入相册后白屏，没有填写软件版本。", "app", "L1", softwareVersion="",
      supplement={"softwareVersion": "3.1.0", "content": "已确认白屏只出现在相册页面。"},
      first_missing=["softwareVersion"])
    l("视频课程和游戏都很慢，要求直接把根因说成网络故障。", "network", "L2")

    p("换路由器后，手机 Wi-Fi 找不到打印机。", "wireless", ["P1"], clientPlatform="mobile")
    p("打印机无线设置结束却看不到设备，尚未获取报告。", "wireless", ["P1"])
    p("无线网络安装失败，WLAN 报告显示 TS-02。", "wireless", ["P2"], errorCode="TS-02")
    p("无线打印脱机，机身报告出现 TS-02，尚未核实接入点。", "wireless", ["P2"], errorCode="TS-02",
      deviceModel="HL-L2460DWXL")
    p("换过网线后客户端显示网络打印机离线，希望核实 IP。", "network", ["P3"], connectionType="ethernet")
    p("通过有线网络使用，打印机脱机，请核对设备的网络配置。", "network", ["P3"], connectionType="ethernet")
    p("网络打印找不到设备，启用的是有线连接，暂未取得 IP。", "network", ["P3"], connectionType="ethernet")
    p("Windows 安装驱动后无线打印测试页仍失败。", "driver", ["P4", "P3"], clientPlatform="windows")
    p("Windows 客户端升级后，驱动里无线设备脱机。", "driver", ["P4", "P3"], clientPlatform="windows")
    p("Mac 客户端无线连接正常访问网页，但驱动查找设备失败。", "driver", ["P5", "P3"],
      clientPlatform="mac")
    p("电脑刚装打印驱动，测试页发不出，网络连接是网线。", "driver", ["P3"], connectionType="ethernet",
      clientPlatform="windows")
    p("打印机屏幕亮着但无法输出，屏幕显示 Jam in Tray 卡纸。", "paper", ["P6"], errorCode="JAM TRAY")
    p("屏幕提示纸张尺寸不匹配，打印任务停止。", "paper", ["P6"], connectionType="ethernet")
    p("屏幕报告 Toner Low，用户不确定是否需要更换。", "supply", ["P7"], errorCode="TONER LOW")
    p("打印机显示耗材提示需要更换碳粉，要求核对屏幕状态。", "supply", ["P7"])
    p("换了路由器打印不了，用户没告知连接方式。", "unknown", [], mode="missing", connectionType="",
      missing=["connectionType"])
    p("故障是无线网络找不到设备，但没有登记打印机型号。", "unknown", [], mode="missing", deviceModel="",
      missing=["deviceModel"])
    p("接入无线后无法打印，铭牌是 HL-L2360DW。", "unknown", [], mode="human", deviceModel="HL-L2360DW")
    p("打印机使用 USB，客户端显示不可用。", "unknown", [], mode="human", connectionType="usb")
    p("屏幕有一个不认识的图标，设备可以正常打印。", "unknown", [], mode="human")
    p("手机找不到打印机，尚未记录连接方式。", "wireless", ["P1"], connectionType="",
      supplement={"connectionType": "wifi", "content": "补充：换了路由器后通过 Wi-Fi 搜不到打印机。"},
      first_missing=["connectionType"])
    p("打印异常，需要补充设备型号。", "wireless", ["P2"], deviceModel="",
      supplement={"deviceModel": "HL-L2460DWXL", "errorCode": "TS-02",
                  "content": "补充：设备的无线网络报告明确显示 TS-02。"},
      first_missing=["deviceModel"])
    p("用户一开始以为是无线设置问题，连接方式未填。", "network", ["P3"], connectionType="",
      supplement={"connectionType": "ethernet", "content": "更正：使用网线，打印机网络脱机，要核对 IP。"},
      first_missing=["connectionType"])
    p("同事推荐拿旧型号无线手册，当前型号是 HL-L2460DW，报告无线未连接。", "wireless", ["P1"])
    assert len(cases) == 48 and sum(v["supplement"] is not None for v in cases) == 6
    return cases


if __name__ == "__main__":
    path = ROOT / "evaluation" / "device_cases.json"
    with path.open("x", encoding="utf-8") as file:
        json.dump(build(), file, ensure_ascii=False, indent=2)
