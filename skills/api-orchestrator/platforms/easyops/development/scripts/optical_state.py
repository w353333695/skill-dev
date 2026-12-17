#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端口光功率状态：路由器监控、交换机监控两个套件共用的参考定义（单一事实源，开发态工具，不进套件包）。

两个采集脚本部署在执行节点上、必须自包含（Python 2.7），所以各自内嵌了一份同样的门限和分档函数；
本模块是它们的参考实现：
  · 构建脚本从 THRESHOLDS 生成别名指标说明里的门限数字（说明里不手写数字）；
  · 测试用 level() / state() 核对两个脚本内嵌的函数与参考实现一致，并核对别名说明里的数字。

档位的分法沿用光模块数字诊断（SFF-8472 DOM）：每个参数有低告警、低预警、高预警、高告警四个门限。
门限是通用值（dBm，对收、发两个方向相同），不读取光模块自身的门限：
  · low_alarm  -15：与现网 Zabbix 触发器「光口收发光功率异常(<-15dBm)」、两个套件原来的光功率告警条件同一口径；
  · low_warning -12：距告警线 3 dB——光功率余量的经验值；
  · high_warning +3 / high_alarm +5：常见 1G、10G 模块的上限在 0.5 dBm 以下，25G、100G 多模模块的发送上限
    可以到 +4.5 dBm 左右；现网 Zabbix 有读数的光功率（25 个 25G 端口）在 -10.2 到 -2.2 dBm 之间。
会被误判的：百兆光模块的发光功率本身就低（约 -19 到 -14 dBm）；长距模块（ER、ZR 等）的接收灵敏度低于 -15 dBm。

用法（只读自检）：
  python3 -I optical_state.py            # 打印各档区间与别名说明
"""
import sys

THRESHOLDS = {"low_alarm": -15.0, "low_warning": -12.0, "high_warning": 3.0, "high_alarm": 5.0}
ORDER = ("normal", "low_warning", "low_alarm", "high_warning", "high_alarm")     # 叙述顺序：轻到重
TEXT = {"normal": u"正常", "low_warning": u"偏低", "low_alarm": u"过低", "high_warning": u"偏高", "high_alarm": u"过高"}
RANK = {"normal": 0, "low_warning": 1, "high_warning": 1, "low_alarm": 2, "high_alarm": 2}


def level(power):
    """一个方向的光功率（dBm）→ 档位；没有读数（None）返回 None。区间边界：低于门限才算，等于门限归较高的那一档。"""
    if power is None:
        return None
    if power < THRESHOLDS["low_alarm"]:
        return "low_alarm"
    if power < THRESHOLDS["low_warning"]:
        return "low_warning"
    if power > THRESHOLDS["high_alarm"]:
        return "high_alarm"
    if power > THRESHOLDS["high_warning"]:
        return "high_warning"
    return "normal"


def state(rx, tx):
    """端口光功率状态：收、发两个方向里最差的一档；两个方向都没有读数返回 None。"""
    levels = [one for one in (level(rx), level(tx)) if one is not None]
    if not levels:
        return None
    return max(levels, key=lambda one: RANK[one])


def description():
    """别名指标「端口光功率状态」的说明（门限数字取自 THRESHOLDS）。"""
    low_alarm, low_warning = THRESHOLDS["low_alarm"], THRESHOLDS["low_warning"]
    high_warning, high_alarm = THRESHOLDS["high_warning"], THRESHOLDS["high_alarm"]
    return (
        u"按端口收、发光功率计算，取两个方向里最差的一档：normal 正常；low_warning 偏低（预警，低于 %g dBm）；"
        u"low_alarm 过低（告警，低于 %g dBm）；high_warning 偏高（预警，高于 %+g dBm）；high_alarm 过高（告警，高于 %+g dBm）。"
        u"只对 link up 且有光功率读数的端口输出。门限对收、发两个方向相同，是通用值，不读取光模块自身的门限；"
        u"百兆光模块的发光功率本身就低（约 -19 到 -14 dBm），会被判成偏低或过低"
        % (low_warning, low_alarm, high_warning, high_alarm))


if __name__ == "__main__":
    low_alarm, low_warning = THRESHOLDS["low_alarm"], THRESHOLDS["low_warning"]
    high_warning, high_alarm = THRESHOLDS["high_warning"], THRESHOLDS["high_alarm"]
    print("normal       正常       %g 到 %+g dBm" % (low_warning, high_warning))
    print("low_warning  偏低（预警） %g 到 %g dBm" % (low_alarm, low_warning))
    print("low_alarm    过低（告警） 低于 %g dBm" % low_alarm)
    print("high_warning 偏高（预警） %+g 到 %+g dBm" % (high_warning, high_alarm))
    print("high_alarm   过高（告警） 高于 %+g dBm" % high_alarm)
    print(description())
    sys.exit(0)
