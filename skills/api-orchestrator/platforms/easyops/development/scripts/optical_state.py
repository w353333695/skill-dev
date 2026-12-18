#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""光功率状态：交换机监控、路由器监控、光纤交换机监控三个套件共用的参考定义（单一事实源，开发态工具，不进套件包）。

采集脚本部署在执行节点上、必须自包含（Python 2.7），所以各自内嵌了一份同样的门限和分档函数；
本模块是它们的参考实现：
  · 构建脚本从 THRESHOLDS / FC_THRESHOLDS 生成别名指标说明里的门限数字（说明里不手写数字）；
  · 测试用 level() / states() 核对脚本内嵌的函数与参考实现一致，并核对别名说明里的数字。

接收、发送各算一个状态（2026-12-18 用户要求）：有接收光功率就有接收状态，有发送光功率就有发送状态，
两者互不影响——接收功率低多半是对端发送弱、线路衰减大或跳线污损，发送功率低多半是本端光模块老化或故障。

档位的分法沿用光模块数字诊断（SFF-8472 DOM）：每个参数有低告警、低预警、高预警、高告警四个门限。
门限是通用值（dBm），不读取光模块自身的门限。

THRESHOLDS——以太网口（交换机监控、路由器监控）：
  · low_alarm  -15：与现网 Zabbix 触发器「光口收发光功率异常(<-15dBm)」、两个套件原来的光功率告警条件同一口径；
  · low_warning -12：距告警线 3 dB——光功率余量的经验值；
  · high_warning +3 / high_alarm +5：常见 1G、10G 模块的上限在 0.5 dBm 以下，25G、100G 多模模块的发送上限
    可以到 +4.5 dBm 左右；现网 Zabbix 有读数的光功率（25 个 25G 端口）在 -10.2 到 -2.2 dBm 之间。

FC_THRESHOLDS——光纤通道口（光纤交换机监控，Brocade 分支）：
  · low_warning -10 / low_alarm -15：与该套件包内原有的「SFP 接收光功率」告警条件对齐
    （原值单位 0.1 dBm，条件写的是 -100 提示、-150 严重）。现网 Zabbix 里没有光纤交换机光功率的数据，
    偏低线不能再往上取；高出的两档与以太网口相同，没有实测依据。

会被误判的（以太网口）：百兆光模块的发送功率本身就低（约 -19 到 -14 dBm）；长距模块（ER、ZR 等）的接收灵敏度低于 -15 dBm。
会被误判的（光纤通道口）：长距模块（LWL、ELWL）的接收灵敏度可能低于 -15 dBm，正常的接收读数也会被判成过低。

用法（只读自检）：
  python3 -I optical_state.py            # 打印两组门限的各档区间和四个方向的别名说明
"""
import sys

THRESHOLDS = {"low_alarm": -15.0, "low_warning": -12.0, "high_warning": 3.0, "high_alarm": 5.0}
FC_THRESHOLDS = {"low_alarm": -15.0, "low_warning": -10.0, "high_warning": 3.0, "high_alarm": 5.0}
ORDER = ("normal", "low_warning", "low_alarm", "high_warning", "high_alarm")     # 叙述顺序：轻到重
TEXT = {"normal": u"正常", "low_warning": u"偏低", "low_alarm": u"过低", "high_warning": u"偏高", "high_alarm": u"过高"}


# 以太网口（缺省）的误判提示：接收、发送各一句，套用门限数字
def default_caveat(direction, thresholds):
    if direction == "rx":
        return u"长距模块（ER、ZR 等）的接收灵敏度低于 %g dBm，正常的接收读数也会被判成过低" % thresholds["low_alarm"]
    return u"百兆光模块的发送功率本身就低（约 -19 到 -14 dBm），正常的读数会被判成偏低或过低"


def level(power, thresholds=THRESHOLDS):
    """一个方向的光功率（dBm）→ 档位；没有读数（None）返回 None。

    区间边界：低于门限才算，等于门限归较高的那一档（等于 low_alarm 是偏低，等于 low_warning 是正常）。
    """
    if power is None:
        return None
    if power < thresholds["low_alarm"]:
        return "low_alarm"
    if power < thresholds["low_warning"]:
        return "low_warning"
    if power > thresholds["high_alarm"]:
        return "high_alarm"
    if power > thresholds["high_warning"]:
        return "high_warning"
    return "normal"


def states(rx, tx, thresholds=THRESHOLDS):
    """端口的接收、发送光功率状态：(接收状态 或 None, 发送状态 或 None)。两个方向各算各的，没有读数的方向是 None。"""
    return level(rx, thresholds), level(tx, thresholds)


def summary(counts):
    """把 {档位: 端口数} 写成「正常 6 个、偏低 1 个」，按轻到重；没有读数返回空串。"""
    if not counts:
        return u""
    return u"、".join(u"%s %d 个" % (TEXT[name], counts[name]) for name in ORDER if counts.get(name))


def description(direction, label, thresholds=THRESHOLDS, scope=u" link up", caveat=None):
    """别名指标的说明，门限数字取自 thresholds。

    direction 是 "rx"（接收）或 "tx"（发送）；label 是这个套件对光功率的叫法（如「端口接收光功率」）；
    scope 是输出范围的叫法，前面带一个空格接在「只对」后面（以太网口是「 link up」，光纤交换机的端口是「在线端口」）；
    caveat 是这个方向容易被误判的提示，不传用以太网口的缺省提示。
    """
    low_alarm, low_warning = thresholds["low_alarm"], thresholds["low_warning"]
    high_warning, high_alarm = thresholds["high_warning"], thresholds["high_alarm"]
    kind = u"接收" if direction == "rx" else u"发送"
    if caveat is None:
        caveat = default_caveat(direction, thresholds)
    return (
        u"按%s所在区间分档：normal 正常；low_warning 偏低（预警，低于 %g dBm）；low_alarm 过低（告警，低于 %g dBm）；"
        u"high_warning 偏高（预警，高于 %+g dBm）；high_alarm 过高（告警，高于 %+g dBm）。"
        u"只对%s、有%s读数的端口输出。门限是通用值，不读取光模块自身的门限；%s"
        % (label, low_warning, low_alarm, high_warning, high_alarm, scope, kind, caveat))


if __name__ == "__main__":
    for name, thresholds in (("以太网口", THRESHOLDS), ("光纤通道口", FC_THRESHOLDS)):
        print("== %s" % name)
        print("   normal       正常       %g 到 %+g dBm" % (thresholds["low_warning"], thresholds["high_warning"]))
        print("   low_warning  偏低（预警） %g 到 %g dBm" % (thresholds["low_alarm"], thresholds["low_warning"]))
        print("   low_alarm    过低（告警） 低于 %g dBm" % thresholds["low_alarm"])
        print("   high_warning 偏高（预警） %+g 到 %+g dBm" % (thresholds["high_warning"], thresholds["high_alarm"]))
        print("   high_alarm   过高（告警） 高于 %+g dBm" % thresholds["high_alarm"])
    print(description("rx", u"端口接收光功率"))
    print(description("tx", u"端口发送光功率"))
    print(description("rx", u"接收光功率", FC_THRESHOLDS, scope=u"在线端口"))
    sys.exit(0)
