"""Freeze fresh acceptance fixtures and independently label allowed evidence."""
import json
from pathlib import Path


def build():
    rows = []

    def add(family, desc, topic, refs=(), *, mode="advice", missing=(), first=(), supplement=None, **fields):
        prefix = "NL" if family == "learning" else "NP"
        number = 1 + sum(row["id"].startswith(prefix) for row in rows)
        ticket = {
            "title": desc[:40], "description": desc, "deviceFamily": family,
            "deviceModel": "HM-Pad X1" if family == "learning" else "HL-L2460DW",
            "softwareVersion": "3.2" if family == "learning" else "",
            "connectionType": "" if family == "learning" else "wifi",
        }
        ticket.update(fields)
        rows.append({"id": f"{prefix}{number:02}", "ticket": ticket, "topic": topic,
                     "expectedAny": list(refs), "missing": list(missing), "firstMissing": list(first),
                     "mode": mode, "supplement": supplement})

    def learning(desc, topic, refs=(), **fields):
        add("learning", desc, topic, refs, **fields)

    def printer(desc, topic, refs=(), **fields):
        add("printer", desc, topic, refs, **fields)

    learning("更新作业应用后点上传就白屏，设置和课程都能打开。", "app", ["L1"])
    learning("点扫描题目之后应用返回桌面，同型号另一台设备正常。", "app", ["L1"])
    learning("课程回放在宿舍 Wi-Fi 一直卡，换手机流量能连续播放。", "network", ["L2"])
    learning("上课视频在客厅一直缓冲，靠近家里的路由器后明显变好。", "network", ["L2"])
    learning("家长端能登录，学习机输入账号点登录显示身份验证失败。", "account", ["L3"])
    learning("课程码验证没问题，但家长账号重新登录失败。", "account", ["L3"])
    learning("学习机出现异常发热和焦味，充电指示灯断续，已停用。", "hardware", ["L4"], mode="human")
    learning("插上充电器时机身异响，拔下后恢复安静，想联系设备检修。", "hardware", ["L4"], mode="human")
    learning("屏幕上出现了没有文字的提示图标，具体功能都没有异常。", "unknown", mode="human")
    learning("打开拍照答疑之后闪退，软件版本尚未提供。", "unknown", mode="missing",
             softwareVersion="", missing=["softwareVersion"])
    learning("视频课程卡住但没有登记设备型号。", "network", ["L2"], deviceModel="",
             first=["deviceModel"], supplement={"deviceModel": "HM-Pad X1",
                 "content": "更正：应用没有闪退，所有设备在当前 Wi-Fi 下播放都缓冲。"})
    learning("更新软件后登录界面闪退，单号没有录型号。", "app", ["L1"], deviceModel="",
             first=["deviceModel"], supplement={"deviceModel": "HM-Pad X1",
                 "content": "更正：登录本身正常，打开答疑相册才会应用崩溃。"})

    printer("更换光猫后，家长手机在 Wi-Fi 里搜索不到这台打印机。", "wireless", ["P1"], clientPlatform="mobile")
    printer("访客 Wi-Fi 上找不到打印机，机身 WLAN 报告还没有打印。", "wireless", ["P1"])
    printer("打印机在无线配网步骤失败，报告码 TS-02，旧资料说先重置。", "wireless", ["P2"],
            errorCode="TS-02", deviceModel="Brother HL-L2460DWXL")
    printer("网络打印机换过地址，有线接入后多台电脑均显示脱机。", "network", ["P3"],
            connectionType="ethernet")
    printer("macOS 升级后打印驱动找不到无线打印机，其他设备可以打印。", "driver", ["P3","P5"],
            clientPlatform="mac")
    printer("Windows 装了打印驱动，但本机的无线测试页不出纸。", "driver", ["P3","P4"],
            clientPlatform="windows")
    printer("发打印任务后机器停止，屏幕报错 Jam Rear。", "paper", ["P6"], errorCode="JAM REAR")
    printer("打印过程中屏幕提示纸张尺寸不匹配，更换了一包纸后出现。", "paper", ["P6"])
    printer("首页显示 Replace Toner，最近一张很好，想确认是否为耗材提示。", "supply", ["P7"],
            errorCode="REPLACE TONER")
    printer("网络设置异常，但铭牌是另一型号 HL-L2395DW。", "unknown", mode="human",
            deviceModel="HL-L2395DW")
    printer("打印机不在线，暂不清楚接入方式。", "unknown", mode="missing", connectionType="",
            missing=["connectionType"])
    printer("开始以为无线配置失败，客服来单要确认连接方式。", "paper", ["P6"], connectionType="",
            first=["connectionType"], supplement={"connectionType": "wifi", "errorCode": "JAM INSIDE",
                "content": "更正：网络连接没有问题，机器显示 Jam Inside。"})
    assert len(rows) == 24 and sum(row["supplement"] is not None for row in rows) == 3
    return rows


if __name__ == "__main__":
    with Path(__file__).with_name("device_cases_v2.json").open("x", encoding="utf-8") as out:
        json.dump(build(), out, ensure_ascii=False, indent=2)
