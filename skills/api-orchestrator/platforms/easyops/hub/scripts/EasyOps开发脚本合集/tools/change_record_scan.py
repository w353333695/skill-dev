#!/usr/bin/env python
# -*- coding: utf-8 -*-
u"""EasyOps 工具：实例变更记录扫描。

功能：
    扫描指定模型在时间范围内的实例变更（CMDB 变更历史）——属性的值变了、关联关系增加或删除、
    实例新增或删除——把每条变更连同负责人和「详情说明」写入「变更记录」模型；然后查出全部未确认的记录，
    通知它们的负责人去确认；最后清理过期的记录（已确认、且变更时间在保留期之前）。

处理过程：
    解析入参与时间 → 解析配置（「配置」留空时用默认配置）→ 展开子模型分组 → 读模型定义（属性的显示名、
    关系的边 ID；把 owner_path 翻译成关系）→ 逐个配置项查变更历史 → 定负责人（含沿关系链路找实例负责人）→
    去掉已写入过的变更 →
        〔预览〕列出会写入的变更、会通知谁、会清理哪些记录
        〔执行〕核对通知方式 → 写入新增记录 → 查出全部未确认的记录、按负责人发通知 → 删除过期记录 → 报告

通知（执行时）：
    写入完后查「变更记录」里所有「是否确认」为「否」的记录，按记录上的负责人分组，给每位负责人发一条通知。
    每次执行都会通知：即使这次没有新增，名下还有未确认记录的负责人也会收到提醒。
    通知里的链接打开后直接显示这个人自己需要确认的记录（与我相关 + 是否确认 = 否）：
        <平台地址>/next/next-cmdb-instance-management/next/CHANGE_RECORD@ONEMODEL/list?relatedToMe=1&aq=[{"$or":[{"confirmed":{"$eq":"否"}}]}]
    没有负责人的未确认记录没法通知，会在报告里列出来。

清理（执行时）：
    删除「是否确认」为「是」、且「变更时间」早于保留期的记录。保留期由入参「已确认记录保留天数」决定，
    默认 365 天（一年），从运行时刻往前算。删除不可恢复；预览时会列出将被删除的记录，执行后的报告里
    逐条列出已删除的记录。按「变更时间」算而不是按确认的时间算——模型里没有确认时间这个字段。

默认配置（「配置」留空时用的就是这一份，内容在本说明的末尾）：
        主机                  新增、删除、agent 状态          负责人：服务集 → 系统 → 负责人A
        静态IP                新增、删除、IP 状态、可达性扫描状态   负责人：主机 → 服务集 → 系统 → 负责人A，找不到再用 设备 → 负责人
        各种数据库、中间件      新增、删除、监听端口、版本       负责人：部署主机 → 服务集 → 系统 → 负责人A
    （部署实例的全部子模型，除了通用实例；按当前环境实际有的子模型展开）
    要改就在这份的基础上增删。

配置怎么写（入参「配置」：多行，每项一个模型；attr / relation / instance 三段按需写，至少写一段）：

    - object_id: HOST                    # 模型 ID
      object_name: 主机                   # 写进记录的「模型」列；不写用模型 ID
      owner: 王五                          # 模型负责人（下面各项没写 owner 时用它）
      owner_path: 部署主机.服务集.系统.负责人   # 实例负责人：沿 CMDB 关系找到的人；可写多条，见示例 ⑤
      children_only: true                 # 只扫这个模型的全部直接子模型（不含它自己），见示例 ⑧
      exclude_children: [通用实例的模型ID]  # children_only 时其中不要的子模型
      attr:                               # ① 属性的值变了
        - id: _agentStatus                #    属性 ID
          name: Agent状态变化              #    写进「变更内容」列；不写用属性的显示名
          owner: 张三                      #    这一项的负责人，优先级最高
      relation:                           # ② 增加 / 删除了关联
        - id: artifactInsts               #    关系在本模型这一侧的边 ID；填整条关系的 ID 也行
          name: 部署实例变化
      instance:                           # ③ 实例本身新增 / 删除
        - id: create                      #    create（新增）或 delete（删除）
          name: 新建主机
        - id: delete
          name: 删除主机

    负责人（只取一个人，取到第一个就停）：配置里各项的 owner → 实例负责人（owner_path）→ 配置里模型的 owner
    → 入参「总负责人」。入参「总负责人」选了人，就一定能定到负责人——除非选的用户在 CMDB 的 USER 模型里已经不存在。

配置示例（各种情况）：

    ① 只关注某几个属性的值变化
        - object_id: HOST
          attr:
            - id: _agentStatus
              name: Agent状态变化
              owner: 张三
            - id: memo
              name: 备注变化

    ② 只关注关联关系的增加和删除（以主机上的「部署实例」「服务集」为例）
        - object_id: HOST
          relation:
            - id: artifactInsts
              name: 部署实例变化
              owner: 李四
            - id: SERVICE_SET@ONEMODEL_hosts_serviceSets_HOST     # 整条关系的 ID 也可以
              name: 服务集变化

    ③ 只关注实例的新增和删除
        - object_id: HOST
          instance:
            - id: create
              name: 新建主机
            - id: delete
              name: 删除主机
              owner: 王五

    ④ 一个模型三段都写
        - object_id: HOST
          object_name: 主机
          owner: 王五
          attr:
            - id: _agentStatus
          relation:
            - id: artifactInsts
          instance:
            - id: create
            - id: delete

    ⑤ 沿关系链路找实例负责人（owner_path）——以数据库中间件为例
        - object_id: CLICKHOUSE@ONEMODEL
          object_name: ClickHouse
          owner_path:
            - 部署主机.服务集.系统.负责人       # 部署实例 → 主机 → 服务集 → 系统 → 系统的负责人
            - 负责人                           # 上一条找不到人时，用部署实例自己的负责人
          attr:
            - id: version
              name: 版本变化
            - id: ports
              name: 端口变化

    ⑥ 多个模型
        - object_id: HOST
          attr:
            - id: _agentStatus
        - object_id: APP_SYSTEM@ONEMODEL
          object_name: 应用系统
          attr:
            - id: status
              name: 状态变化
              owner: 赵六

    ⑦ 最简写法（名称、负责人都不写：名称用默认值，负责人用模型 owner 或「总负责人」）
        - object_id: HOST
          relation:
            - id: artifactInsts
          instance:
            - id: create

    ⑧ 一组模型：某个模型的全部直接子模型（children_only）
        - object_id: ARTIFACT_INST@ONEMODEL
          children_only: true
          exclude_children: [GENERAL_ARTIFACT_INSTANCE@ONEMODEL]
          owner_path: 部署主机.服务集.系统.负责人A
          attr:
            - id: ports
            - id: version
          instance:
            - id: create
            - id: delete
        # 这一行写「部署主机」而不写「主机」：个别模型上还有一条「关联主机」也指向主机，写「主机」会有歧义

    写法说明：按上面的逐行写法写（也可以直接写 JSON）。name、owner 都可以不写；行尾可以写 # 注释。
    关系的边 ID 在「模型管理 → 该模型 → 关系」里看，取本模型这一侧的。

owner_path（实例负责人，可选）：
    沿 CMDB 关系找到变更实例的负责人。写在模型这一级，对这个模型的全部关注点生效；可以写一条，也可以写多条
    （每行一条「- 」，按顺序取第一条找得到人的）。开头的「.」写不写都行。
    每一段是一个关系，依次认：边 ID；侧名（关系在这一侧的名字，如「部署主机」「服务集」）；对端模型名（如「系统」）；
    写「负责人」时取平台标准的负责人关系（边 ID 是 owner / owners）。最后一步必须到用户（USER）。
    同一条路径找到多个人时取第一个，报告里会写明；实例已经删除、或这条路径上没有关联时看下一条路径，
    再没有就按后面的级别找。某一段匹配不到或有歧义时，报告的「问题」里会列出这个模型上可用的关系。
    实测（172.30.0.90）：ClickHouse 部署实例的「部署主机.服务集.系统.负责人」→ host.serviceSets.system.owner。

children_only（一组模型，可选）：
    只扫这个模型的全部【直接子模型】，不含这个模型自己；每个子模型共用这一条里写的 attr / relation / instance /
    owner_path，记录的「模型」列用子模型自己的名称。exclude_children 里列的子模型跳过；已经在配置里单独写过的
    子模型按单独写的那条算（不会被重复扫）。
    用途：各种数据库、中间件是「部署实例」的一堆子模型，而且每个环境装的都不一样——写父模型加 children_only，
    就能按当前环境实际有的子模型展开，不用把几十个模型 ID 都写出来。
    展开结果在报告里有一行（「… 的子模型展开：N 个」）。

「详情说明」怎么写（记录里的一列）：
    新建实例"造价数据库管理系统(最大磁盘使用率)"        删除实例"qa-host-5-32-alpha"
    agent状态"正常"变为"已卸载"                          备注"空"变为"hahaah"
    增加关联部署实例"mysql-query-console-standalone-NA"    删除关联服务集"easyops-visual-builder"
    · 属性的名称取模型里的显示名；值是空写「空」，布尔写「是」「否」。
    · 新旧值是列表或字典时不展开，只写「已变更」（列表带项数变化）；完整的新旧值看变更记录URL。
    · 同一条变更命中配置里的多项时用「；」连接，最多描述 5 项，其余合并成「等 N 项」。
    · 值超过 60 个字符时只显示不同的部分（相同的前后缀用省略号代替）；差别没法用一句话说清时写「已变更（内容较长）」。

负责人：
    写的姓名按 CMDB 用户（USER 模型）的用户名或昵称匹配；这一级匹配不到就看下一级。
    昵称重名（同一个昵称对应多个用户）时没法确定是谁，不按昵称取，在报告里列出来——请改填用户名。
    四级都匹配不到的变更【不写入】，在报告里列出来；修正配置后重跑即可补上。

「变更记录」模型每条记录：
    模型 / 变更内容 / 详情说明 / 变更时间 / 变更记录URL（唯一键）/ 实例URL / 负责人 / 是否确认（新建为「否」）。
    已写入过的变更（按变更记录URL 里的事件 ID 判断）再次扫描时跳过：不改「是否确认」等
    人工修改，也不重复写入。平台地址变了也不会重复写入。

扫描口径：
    · object_id 精确匹配，不含子模型（要扫子模型用 children_only）。
    · attr 只记「属性被修改」的变更；relation 记关系的增加和删除；instance 记实例的新增和删除。
    · 变更时间取实例的更新时间（变更真正发生的时刻）。删除实例的事件里带的是实例最后一次更新的时间，
      所以删除用这条历史的落库时间。
    · 同一条变更在变更历史里可能有多份内容相同的记录，按事件 ID 合并；关系事件的几份记录事件 ID 各不相同，
      按「同一对实例的同一种事件不会相邻发生两次」合并。
    · 变更历史是异步落库的：刚手动改完的变更要过一两分钟才查得到。
    · 配置里的 ID 在模型上找不到时会当作一个问题列在报告里（退出码 1），其余项照常处理。

动作：
    预览（默认）：列出会写入的记录、会通知谁、会清理哪些记录；不写 CMDB，不发通知，不删除。
    执行：写入新增记录 → 按未确认记录通知负责人 → 删除过期记录。

入参（平台执行时注入同名变量；本地调试用环境变量 EASYOPS_TOOL_<名称大写> 或命令行 名称=值）：
    start_time      开始时间，留空 = 结束时间的 7 天前。格式 2026-12-17 或 2026-12-17 10:00:00
    end_time        结束时间，留空 = 现在。只写日期时指当天 23:59:59
    config          配置，写法见上。留空 = 用默认配置（主机、静态IP、各种数据库中间件，内容见本说明末尾）
    general_owner   总负责人：CMDB 用户，可多选；按选择顺序取第一个匹配到的
    notify_method   必填。通知方式（通知管理里已启用的方式）
    action         预览（默认）或 执行
    retention_days  已确认记录保留天数（执行时清理用）：删除「变更时间」在这个天数之前、且已确认的记录。
                    留空 = 365 天（一年）；必须是 1～36500 的整数
    log_level       日志级别（隐藏）：ERROR（默认）/ INFO / WARN / DEBUG。DEBUG 输出每次请求的请求体和完整响应体

输出：
    PutStr("summary", ...)  一行汇总，第一行就是结论
    PutStr("report", ...)   完整报告（配置来源、子模型展开、各配置项的命中数、逐条变更与详情说明、未确认记录与通知对象、清理结果）
    失败时原因与报告同时写进标准错误日志（平台执行详情的「脚本输出」），默认日志级别可见。

接口（全部是内部 API：请求头 org / user / Host，不需要登录 Cookie）：
    CMDB（默认端口 8079）：
        GET  /change/history                              变更历史（system=cmdb 必填；
                                                           with_children / without_total 必传，缺省接口直接 400）
        GET  /object/<模型ID>                             模型定义（属性的显示名、关系的边 ID）
        GET  /object/<模型ID>/child                      模型的直接子模型（children_only 展开用）
        GET  /object_id_map_name                          模型 ID → 模型名称（认路径里的「对端模型名」时用）
        POST /v3/object/USER/instance/_search             按用户名、昵称、实例 ID 找负责人
        POST /v3/object/<模型ID>/instance/_search           沿关系路径找实例负责人（fields 里写「边1.边2.….name」）
        POST /v3/object/<变更记录模型>/instance/_search     查已写入的变更、未确认的记录、过期的记录
        POST /object/<变更记录模型>/instance/_import       写入变更记录（按 变更记录URL upsert）
        DELETE /object/<变更记录模型>/instance_batch        删除过期的记录
    通知服务 msgsender（默认端口 8095）：
        GET  /api/v1/message_sender/method                启用中的通知方式
        POST /api/v1/message_sender/send_message          发送

地址：
    平台主机与组织号取 agent 配置文件 conf.yaml（command.server_groups[0].hosts[0].ip、base.client_id），
    读不到时依次取环境变量 EASYOPS_CMDB_BACKEND_URL / EASYOPS_MSGSENDER_BACKEND_URL / EASYOPS_CONSOLE_URL
    （或 EASYOPS_CMDB_FRONTEND_URL），都没有就报错，不会去连 127.0.0.1。

命令行（本地调试用；平台执行时不经过这里）：
    python change_record_scan.py [选项] [名称=值 ...]

    选项：
      -h, --help              显示本说明和默认配置并退出
      --version               显示版本号并退出
      --config-file 路径      从文件读配置（推荐：配置是多行文本，命令行里不好写）
      --cmdb-url 地址         指定 CMDB 地址，如 http://10.0.0.1:8079
      --msg-url 地址          指定通知服务地址，如 http://10.0.0.1:8095
      --console-url 地址      指定平台访问地址（拼链接用），如 http://10.0.0.1
    也支持不带横线的写法：action=预览 notify_method=easyops_site_message

退出码：
    0  完成：预览；或执行且没有遗留问题
    1  有遗留问题（看报告里的「问题」）：配置里的 ID 或 owner_path 在模型上匹配不到或有歧义、
       子模型展开不出来、有变更定不到负责人（未写入）、有未确认记录没有负责人、写入后回读数量对不上、
       有负责人没收到通知、有过期记录没删掉
    2  没有写入、删除任何记录就中止：参数错误（含保留天数不合法）、配置解析失败、接口报错、
       变更记录模型不存在、通知方式无效

示例：
    # 1) 预览：不填配置 = 用默认配置，看最近 7 天会写入哪些变更、通知谁、清理哪些记录
    EASYOPS_ORG=1888 EASYOPS_USER=easyops EASYOPS_CMDB_BACKEND_URL=http://10.0.0.1:8079 \\
        EASYOPS_MSGSENDER_BACKEND_URL=http://10.0.0.1:8095 EASYOPS_CONSOLE_URL=http://10.0.0.1 \\
        python change_record_scan.py notify_method=easyops_site_message

    # 2) 预览：用自己的配置
    python change_record_scan.py --config-file config.yaml notify_method=easyops_site_message

    # 3) 执行：写入、通知、清理（已确认记录保留 180 天），打开调试日志
    python change_record_scan.py --config-file config.yaml notify_method=easyops_site_message \\
        general_owner=wwh action=执行 retention_days=180 log_level=DEBUG
"""
import json
import logging
import os
import platform
import re
import sys
import time
import traceback

try:
    import ssl
except ImportError:                 # pragma: no cover - 极简环境
    ssl = None
try:
    import yaml
except ImportError:                 # 没有 yaml 库时按固定格式逐行解析配置
    yaml = None

IS_PY2 = sys.version_info[0] == 2
if IS_PY2:
    import urllib2 as _urlrequest
    import urllib as _urlparse
    from urllib2 import HTTPError as _HTTPError
    from urllib2 import URLError as _URLError
else:
    import urllib.request as _urlrequest
    import urllib.parse as _urlparse
    from urllib.error import HTTPError as _HTTPError
    from urllib.error import URLError as _URLError

_NUMBER_TYPES = (int, long, float) if IS_PY2 else (int, float)   # noqa: F821（py2 才有 long）
_STRING_TYPES = (str, unicode) if IS_PY2 else (str,)           # noqa: F821（py2 才有 unicode）

TOOL_NAME = u'实例变更记录扫描'
TOOL_VERSION = '1.4.1'

# ---- 写入目标：「变更记录」模型 ----
RECORD_MODEL = 'CHANGE_RECORD@ONEMODEL'   # 模型 ID
RECORD_UNIQUE_KEY = 'change_url'          # 唯一键：变更记录URL
RECORD_OWNER_FIELD = 'owner'              # 模型上指向 USER 的关系字段（负责人）
RECORD_DETAIL_FIELD = 'detail'            # 模型上放「详情说明」的属性
RECORD_CONFIRMED = u'否'                  # 新建记录的「是否确认」
RECORD_CONFIRMED_YES = u'是'                  # 已确认（清理的对象）
PENDING_FILTER = '[{"$or":[{"confirmed":{"$eq":"%s"}}]}]'   # 列表页 aq 参数里的过滤条件：是否确认 = 否

# ---- 配置的三段与对应的事件 ----
SECTION_KEYS = ('attr', 'relation', 'instance')
SECTION_LABELS = {'attr': u'属性', 'relation': u'关系', 'instance': u'实例'}
OWNER_LABELS = {'attr': u'属性项负责人', 'relation': u'关系项负责人', 'instance': u'实例项负责人'}
PATH_OWNER_LABEL = u'实例负责人'          # owner_path 沿关系找到的人
SCALAR_LIST_KEYS = ('owner_path', 'exclude_children')   # 这些键下面跟纯文本的「- 」列表项
LIST_KEYS = SECTION_KEYS + SCALAR_LIST_KEYS             # 这些键下面可以跟「- 」列表项
OWNER_EDGES = ('owner', 'owners')       # 路径里写「负责人」时认的边 ID（平台标准的负责人关系）
TOPIC_MODIFY = 'event.instance.modify'                      # 编辑实例
TOPIC_RELATION_CREATE = 'event.instance_relation.create'    # 新增实例关系
TOPIC_RELATION_DELETE = 'event.instance_relation.delete'    # 删除实例关系
INSTANCE_EVENTS = {'create': 'event.instance.create', 'delete': 'event.instance.delete',
                   u'新增': 'event.instance.create', u'删除': 'event.instance.delete'}
INSTANCE_VERBS = {'event.instance.create': u'新建实例', 'event.instance.delete': u'删除实例'}

# ---- 扫描范围与批量大小 ----
DEFAULT_DAYS = 7          # 开始时间留空时，取结束时间的几天前
PAGE_SIZE = 1000          # 变更历史每页条数（接口上限 3000）
MAX_PAGES = 1000          # 每个配置项最多翻多少页
PATH_BATCH = 100          # 沿关系路径找实例负责人时，一批查多少个实例
DETAIL_ITEMS_MAX = 5      # 详情说明里一条变更最多描述几项，其余合并成「等 N 项」
DETAIL_VALUE_MAX = 60     # 详情说明里单个值最多保留多少个字符，超出的截断
EXISTING_CHUNK = 200      # 查「已写入的变更」时，一批比对多少个事件 ID
WRITE_BATCH = 200         # 每批写入多少条记录
RECORD_PAGE_SIZE = 3000   # 查「变更记录」时每页条数（上限 3000）
DELETE_BATCH = 100        # 删除过期记录时，每批删多少条
DEFAULT_RETENTION_DAYS = 365  # 已确认记录的默认保留天数（一年）
HTTP_TIMEOUT = 30         # 单次请求超时秒数
READBACK_RETRY = 3        # 写入后回读数量对不上时，隔几秒再读一次

CMDB_PORT = 8079
MSGSENDER_PORT = 8095
HOST_HEADER = 'admin.easyops.local'
HISTORY_PATH = '/change/history'
MODEL_PATH = '/object/%s'
NAME_MAP_PATH = '/object_id_map_name'
CHILDREN_PATH = '/object/%s/child'
SEARCH_PATH = '/v3/object/%s/instance/_search'
IMPORT_PATH = '/object/%s/instance/_import'
NOTIFY_CONFIG_MODEL = '_MSGSENDER_NOTIFY_CONFIG@EASYOPS'
METHOD_PATH = '/api/v1/message_sender/method'
SEND_PATH = '/api/v1/message_sender/send_message'
CHANGE_URL_PATH = '/next/cmdb-changelog/detail/%s'
INSTANCE_URL_PATH = '/next/next-cmdb-instance-management/next/%s/instance/%s'
LIST_URL_PATH = '/next/next-cmdb-instance-management/next/%s/list'
PENDING_LIST_PATH = '/next/next-cmdb-instance-management/next/%s/list?relatedToMe=1&aq=%s'   # 与我相关 + aq 过滤
DELETE_PATH = '/object/%s/instance_batch'
SEND_FLAG_TEXT = {
    'not support': u'通知服务里没有这种通知方式（接口返回 not support）',
    'disable': u'这种通知方式已被停用（接口返回 disable）',
    'error': u'通知方式自己的发送脚本报错（接口返回 error）；原因在通知服务的日志里',
}

AGENT_CONF_PATH = (r'C:\easyOps\agent\conf\conf.yaml' if platform.system().lower() == 'windows'
                   else '/usr/local/easyops/agent/conf/conf.yaml')   # 平台主机与组织号优先从这里取
AGENT_CONFIG_CACHE = None
CONFIG_PARSER = u''       # 这次的配置是按什么解析的（报告里写明，排障用）
CLI = {'cmdb_url': '', 'msg_url': '', 'console_url': '', 'config_file': None}
INPUT_NAMES = ('start_time', 'end_time', 'config', 'general_owner', 'notify_method', 'action', 'retention_days',
               'log_level')
CLI_FLAGS = ('h', 'help', 'version', 'config-file', 'cmdb-url', 'msg-url', 'console-url')

# 「配置」入参留空时用的默认配置（工具页面上该入参的默认值也是这一份，打包脚本从这里取）。
# 三组：主机 / 静态IP / 各种数据库中间件（部署实例的全部子模型，除了通用实例）。改这里两处同时生效。
# 头两行要短：执行表单上这个文本框默认只露出两行（一行能排约 628px），露出的是这两行。
DEFAULT_CONFIG = u"""# 默认配置，可按需增删；写法和示例见工具详情页的 Script Info
# 三组：主机、静态IP、各种数据库中间件；owner_path 沿 CMDB 关系找实例的负责人

# 主机：新增、删除、agent 状态（owner_path 开头的「.」写不写都行）
- object_id: HOST
  object_name: 主机
  owner_path: .服务集.系统.负责人A
  attr:
    - id: _agentStatus
  instance:
    - id: create
    - id: delete

# 静态IP：新增、删除、IP 状态、可达性扫描状态
- object_id: STATIC_IP@ONEMODEL
  object_name: 静态IP
  owner_path:
    - .主机.服务集.系统.负责人A
    - 设备.负责人
  attr:
    - id: state
    - id: pingReachableState
  instance:
    - id: create
    - id: delete

# 各种数据库、中间件：部署实例的全部子模型，除了通用实例（按当前环境实际有的子模型展开）
# 这一组写「部署主机」而不写「主机」：有的模型上还有一条「关联主机」也指向主机，写「主机」会有歧义
- object_id: ARTIFACT_INST@ONEMODEL
  children_only: true
  exclude_children: [GENERAL_ARTIFACT_INSTANCE@ONEMODEL]
  owner_path: .部署主机.服务集.系统.负责人A
  attr:
    - id: ports
    - id: version
  instance:
    - id: create
    - id: delete
"""


class GuardError(Exception):
    u"""参数、环境或校验错误。消息直接给使用者看；report 可带一份完整报告。"""

    def __init__(self, message, report=None):
        Exception.__init__(self, message)
        self.message = message
        self.report = report


class ApiError(Exception):
    u"""接口调用失败。status 是 HTTP 状态码（连接失败时为 None），detail 是平台返回的错误原文。"""

    def __init__(self, message, status=None, detail=u''):
        Exception.__init__(self, message)
        self.message = message
        self.status = status
        self.detail = detail


# ---------------------------------------------------------------------------
# 文本与类型（py2 / py3 兼容）
# ---------------------------------------------------------------------------
def _text(value):
    u"""统一成文本：py2 得到 unicode，py3 得到 str。"""
    if value is None:
        return u'' if IS_PY2 else ''
    if IS_PY2:
        if isinstance(value, unicode):
            return value
        if isinstance(value, str):
            try:
                return value.decode('utf-8')
            except UnicodeDecodeError:
                return value.decode('utf-8', 'replace')
        return unicode(value)
    if isinstance(value, bytes):
        return value.decode('utf-8', 'replace')
    return str(value)


def _output_text(value):
    u"""输出用文本：PutStr 与 print 在 py2 agent 里要 utf-8 bytes，不能留给它做 ascii 隐式编码。"""
    text = _text(value)
    if IS_PY2 and isinstance(text, unicode):
        return text.encode('utf-8')
    return text


def _exception_text(error):
    return _text(getattr(error, 'message', None) or error)


def _json_text(value):
    u"""紧凑（不带空格）、保留中文、键排序（py2 的字典没有稳定顺序）的 JSON 文本。"""
    return _text(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')))


def _int(value, default=0):
    u"""转整数；空值、布尔、不可转换时返回 default。"""
    try:
        if value is None or value == '' or isinstance(value, bool):
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _pick(item, *names):
    u"""按顺序取第一个非空字段（兼容不同平台版本的下划线 / 驼峰键名）。"""
    for name in names:
        value = item.get(name)
        if value not in (None, ''):
            return value
    return u''


def _fmt_time(seconds):
    return _text(time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(seconds)))


def _short(text, limit=DETAIL_VALUE_MAX):
    u"""超过 limit 个字符时截断并加省略号（详情说明是一句话的摘要，完整的新旧值看变更记录URL）。"""
    text = _text(text)
    return text if len(text) <= limit else text[:limit] + u'…'


class _Utf8Stream(object):
    u"""把日志流包一层：写入前统一成 utf-8，避免 py2 往 ascii 流写中文时报编码错误。"""

    def __init__(self, stream):
        self._stream = stream

    def write(self, text):
        self._stream.write(_output_text(text))

    def flush(self):
        self._stream.flush()


LOGGER = logging.getLogger('change_record_scan')


def _init_logger():
    u"""日志默认 ERROR；入参 log_level 或环境变量 EASYOPS_LOG_LEVEL / LOG_LEVEL 可切到 INFO / DEBUG。"""
    raw = _text(_input('log_level', '')) or os.environ.get('EASYOPS_LOG_LEVEL') or os.environ.get('LOG_LEVEL') or 'ERROR'
    name = raw.strip().upper()
    if name not in ('DEBUG', 'INFO', 'WARN', 'ERROR'):
        name = 'ERROR'
    LOGGER.setLevel({'DEBUG': logging.DEBUG, 'INFO': logging.INFO, 'WARN': logging.WARNING}.get(name, logging.ERROR))
    if not LOGGER.handlers:
        handler = logging.StreamHandler(_Utf8Stream(sys.stderr))
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        LOGGER.addHandler(handler)
    LOGGER.propagate = False


# ---------------------------------------------------------------------------
# 入参（平台注入 globals 同名变量；本地调试兼容环境变量与命令行）
# ---------------------------------------------------------------------------
def _argv_pairs():
    u"""命令行入参归一为 (名称, 值)：兼容 name=value、--name=value、--name value、--flag。"""
    pairs = []
    args = sys.argv[1:]
    index = 0
    while index < len(args):
        text = _text(args[index])
        if text.startswith('-') and len(text) > 1 and not text.startswith('---'):
            body = text.lstrip('-')
            if '=' in body:
                key, val = body.split('=', 1)
                pairs.append((key, val))
            elif index + 1 < len(args) and not _text(args[index + 1]).startswith('-'):
                pairs.append((body, _text(args[index + 1])))
                index += 1
            else:
                pairs.append((body, ''))
        elif '=' in text:
            key, val = text.split('=', 1)
            pairs.append((key, val))
        index += 1
    return pairs


def _input(name, default=None):
    value = globals().get(name)
    if value not in (None, ''):
        return value
    value = os.environ.get('EASYOPS_TOOL_' + name.upper())
    if value not in (None, ''):
        return value
    for key, val in _argv_pairs():
        if key == name or key == name.replace('_', '-'):
            return val
    return default


def _read_cli_flags():
    known = set(CLI_FLAGS) | set(INPUT_NAMES) | set([name.replace('_', '-') for name in INPUT_NAMES])
    for key, val in _argv_pairs():
        if key not in known:
            raise GuardError(u'无法识别的命令行选项：%s。用 -h 或 --help 查看用法。' % _text(key))
        if key in ('cmdb-url', 'cmdb_url'):
            CLI['cmdb_url'] = val
        elif key in ('msg-url', 'msg_url'):
            CLI['msg_url'] = val
        elif key in ('console-url', 'console_url'):
            CLI['console_url'] = val
        elif key in ('config-file', 'config_file'):
            try:
                with open(val, 'rb') as stream:
                    CLI['config_file'] = _text(stream.read())
            except Exception as error:
                raise GuardError(u'读不到配置文件「%s」：%s' % (_text(val), _exception_text(error)))


def _action():
    action = _text(_input('action', u'预览')).strip() or u'预览'
    if action not in (u'预览', u'执行'):
        raise GuardError(u'「动作」只支持 预览 或 执行，当前：%s。没有写入任何记录，也没有发通知。' % action)
    return action


def _retention_days():
    u"""入参「已确认记录保留天数」→ 整数。留空 = 365 天（一年）；必须是 1～36500 的整数（上限 100 年，
    免得算出没法表示的日期）。"""
    raw = _text(_input('retention_days', '')).strip()
    if not raw:
        return DEFAULT_RETENTION_DAYS
    if not re.match(r'^\d+$', raw) or not 1 <= int(raw) <= 36500:
        raise GuardError(u'「已确认记录保留天数」必须是 1～36500 的整数（留空 = 365 天，即一年），当前：「%s」。'
                         u'没有写入、删除任何记录，也没有发通知。' % raw)
    return int(raw)


TIME_RE = re.compile(r'^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?$')


def _parse_time(raw, default, is_end):
    u"""入参时间 → 时间戳。接受 2026-12-17、2026-12-17 10:00、2026-12-17 10:00:00（日期与时间之间可用空格或 T）。
    只写日期时：开始时间指当天 00:00:00，结束时间指当天 23:59:59。"""
    text = _text(raw).strip()
    if not text:
        return default
    found = TIME_RE.match(text)
    if not found:
        raise GuardError(u'时间格式不对：「%s」。请写成 2026-12-17 或 2026-12-17 10:00:00。没有写入任何记录，也没有发通知。' % text)
    year, month, day = _int(found.group(1)), _int(found.group(2)), _int(found.group(3))
    hour, minute, second = _int(found.group(4), None), _int(found.group(5), None), _int(found.group(6), None)
    if hour is None and is_end:
        hour, minute, second = 23, 59, 59
    try:
        stamp = time.mktime((year, month, day, hour or 0, minute or 0, second or 0, 0, 0, -1))
    except (OverflowError, ValueError):
        stamp = None
    if stamp is None or time.strftime('%Y-%m-%d', time.localtime(stamp)) != '%04d-%02d-%02d' % (year, month, day):
        raise GuardError(u'日期不存在：「%s」。没有写入任何记录，也没有发通知。' % text)
    return stamp


def _values(raw):
    u"""多值归一成去重的文本列表：接受 list/tuple、JSON 数组字符串、逗号 / 分号 / 顿号 / 换行分隔的文本。
    元素是对象时取 instanceId，其次 name。"""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        text = _text(raw).strip()
        if not text:
            return []
        parsed = None
        if text.startswith('['):
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
        items = parsed if isinstance(parsed, list) else re.split(u'[,，;；、\r\n]+', text)
    result = []
    for item in items:
        if isinstance(item, dict):
            item = item.get('instanceId') or item.get('name')
        value = _text(item).strip().strip(u'"\'')
        if value and value not in result:
            result.append(value)
    return result


def _names(raw):
    u"""配置里的 owner：可以写一个人，也可以用逗号、顿号、空格分隔写多个（按书写顺序取第一个匹配到的）。"""
    result = []
    for item in _values(raw):
        for name in re.split(u'\\s+', item):
            if name and name not in result:
                result.append(name)
    return result


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
def _unquote(text):
    if len(text) >= 2 and text[0] == text[-1] and text[0] in (u'"', u"'"):
        return text[1:-1]
    return text


def _strip_comment(text):
    u"""去掉行尾的 # 注释（# 在行首或前面是空白；引号里的 # 不算）。"""
    quote = None
    for index, char in enumerate(text):
        if quote:
            if char == quote:
                quote = None
        elif char in (u'"', u"'"):
            quote = char
        elif char == u'#' and (index == 0 or text[index - 1].isspace()):
            return text[:index].rstrip()
    return text


def _parse_config_lines(text):
    u"""没有 yaml / json 可用时，按固定格式逐行解析（只支持逐行的块写法；写成一行的中括号形式要有 yaml 库）：
    顶层「- 」开头的行是一个模型；模型里 attr / relation / instance / owner_path / exclude_children 下面缩进的「- 」行
    是它的一项；其余行写进最近的一项。列表项比段落名再缩进一级、或与段落名齐平（attr: 的下一行直接写「- 」）两种写法都认。
    owner_path / exclude_children 的列表项是一段纯文本（一条路径 / 一个模型 ID），不带「名称:」。
    行尾的 # 注释忽略。解析不了的行报 GuardError（带行号）。"""
    models, model, item, item_indent, list_key, base = [], None, None, -1, None, None
    model_indent = -1                    # 最近一行写在模型上的键的缩进：缩进不比它深的行都属于模型，不属于某一项
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.expandtabs(2).rstrip()
        body = _strip_comment(line.strip()).strip()
        if not body:
            continue
        indent = len(line) - len(line.lstrip())
        if base is None:
            base = indent
        parts = re.split(u'[:：]', body.lstrip(u'-').strip(), 1)
        is_item = body.startswith(u'-') and model is not None and indent > base
        if len(parts) != 2:
            if is_item and list_key in SCALAR_LIST_KEYS:      # owner_path / exclude_children 下的纯文本项
                key, value = None, _unquote(body.lstrip(u'-').strip())
            else:
                raise GuardError(u'配置第 %d 行不是「名称: 值」的写法：%s' % (number, _text(raw).strip()))
        else:
            key, value = parts[0].strip(), _unquote(parts[1].strip())
        fresh = False
        if is_item:
            if not list_key:                 # attr / relation / instance 列表里的一项
                raise GuardError(u'配置第 %d 行的列表项要放在 attr、relation、instance、owner_path 或 exclude_children 下面：%s'
                                 % (number, _text(raw).strip()))
            if key is None:                  # 纯文本列表项
                model[list_key].append(value)
                item, item_indent = None, -1
                continue
            item, item_indent, fresh = {}, indent - 1, True
            model[list_key].append(item)
        elif body.startswith(u'-') or model is None:      # 一个模型（整份配置不带「- 」时也当作一个模型）
            model, list_key = {'attr': [], 'relation': [], 'instance': [], 'owner_path': [], 'exclude_children': []}, None
            models.append(model)
            item, item_indent = model, indent - 1
        # 新建列表项的那一行写进这一项；其余的行：缩进比这一项深、也比模型上的键深，才属于这一项
        target = item if (fresh or (item is not None and item is not model and indent > item_indent and indent > model_indent)) else model
        target[key] = value
        if target is model:
            model_indent = indent
            if key in LIST_KEYS and not value:
                model[key] = []               # 这一段下面是列表项
                list_key = key
                item, item_indent = model, indent - 1
    return models


def _truthy(raw):
    u"""children_only 这类开关的取值：布尔，或字符串 true / yes / 1 / 是（不分大小写）。"""
    if isinstance(raw, bool):
        return raw
    return _text(raw).strip().lower() in (u'true', u'yes', u'1', u'是', u'on')


def _id_list(raw):
    u"""模型 ID 列表：一个列表、一个逗号分隔的字符串、或写成一行的中括号形式「[a, b]」都认。返回去重后的 ID 列表。"""
    if raw is None or raw == u'':
        raw = []
    if isinstance(raw, _STRING_TYPES):
        raw = [raw]
    if not isinstance(raw, list):
        return None
    result = []
    for one in raw:
        object_id = _text(one.get('objectId') or one.get('id') or u'').strip() if isinstance(one, dict) else _text(one).strip()
        for piece in re.split(u'[,，;；\s]+', object_id.strip(u'[]「」')):
            piece = _unquote(piece.strip())
            if piece and piece not in result:
                result.append(piece)
    return result


def _config(raw):
    u"""配置 → [{object_id, object_name, owner: [姓名], owner_path: [路径], children_only, exclude_children: [模型ID],
    attr: [...], relation: [...], instance: [...]}]，每一项是 {id, name, named, owner, kind, topic, field}。
    依次按 JSON、YAML（有 yaml 库时）、固定格式逐行解析。"""
    global CONFIG_PARSER
    if isinstance(raw, (list, tuple, dict)):
        data, CONFIG_PARSER = raw, u'结构化数据'
    else:
        text = _text(raw).strip()
        if not text:
            raise GuardError(u'「配置」为空。请按下面的格式填写，每项一个模型：\n'
                             u'- object_id: HOST\n  attr:\n    - id: _agentStatus')
        data = None
        try:
            data = json.loads(text)
            CONFIG_PARSER = u'JSON'
        except ValueError:
            data = None
        if data is None and yaml is not None:
            try:
                data = yaml.safe_load(text.encode('utf-8') if IS_PY2 else text)
                CONFIG_PARSER = u'yaml 库'
            except Exception:
                data = None
        if data is None:
            data = _parse_config_lines(text)
            CONFIG_PARSER = u'逐行解析'
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not data:
        raise GuardError(u'「配置」必须是一个列表（每项一个模型），当前不是。没有写入任何记录，也没有发通知。')
    models = []
    for number, item in enumerate(data, 1):
        if not isinstance(item, dict):
            raise GuardError(u'配置第 %d 项不是模型定义（应写成「- object_id: ...」）。' % number)
        object_id = _text(item.get('object_id') or item.get('objectId') or u'').strip()
        if not object_id:
            raise GuardError(u'配置第 %d 项缺少 object_id。' % number)
        model = {'object_id': object_id,
                 'object_name': _text(item.get('object_name') or item.get('objectName') or u'').strip(),
                 'owner': _names(item.get('owner'))}
        # owner_path：一条路径，或每行一条的列表；开头的「.」写不写都行
        raw_paths = item.get('owner_path')
        if raw_paths is None or raw_paths == u'':
            raw_paths = []
        if isinstance(raw_paths, _STRING_TYPES):
            raw_paths = [raw_paths]
        if not isinstance(raw_paths, list):
            hint = u'（当前环境没有 yaml 库，写成一行的中括号形式要有 yaml 库）' if yaml is None else u''
            raise GuardError(u'配置第 %d 项（%s）的 owner_path 要写成一条路径，或每行一条「- 」的列表%s。'
                             % (number, object_id, hint))
        model['owner_path'] = []
        for raw_path in raw_paths:
            path = _text(raw_path).strip()
            while path.startswith(u'.'):
                path = path[1:].strip()
            if path and path not in model['owner_path']:
                model['owner_path'].append(path)
        # children_only：只扫这个模型的直接子模型（展开见 _expand_children）；exclude_children：其中不要的子模型
        skip = _id_list(item.get('exclude_children'))
        if skip is None:
            raise GuardError(u'配置第 %d 项（%s）的 exclude_children 要写成模型 ID 的列表，如 [GENERAL_ARTIFACT_INSTANCE@ONEMODEL]。'
                             % (number, object_id))
        model['children_only'] = _truthy(item.get('children_only'))
        model['exclude_children'] = skip
        total = 0
        for kind in SECTION_KEYS:
            raw_items = item.get(kind) or []
            if isinstance(raw_items, dict):      # 简写：{属性ID: 名称} 或 {属性ID: {name, owner}}
                raw_items = [(dict(v, id=k) if isinstance(v, dict) else {'id': k, 'name': v})
                             for k, v in raw_items.items()]
            if not isinstance(raw_items, list):
                hint = u'（当前环境没有 yaml 库，请按逐行的写法写，不要写成一行的中括号形式）' if yaml is None else u''
                raise GuardError(u'配置第 %d 项（%s）的 %s 要写成列表%s。' % (number, object_id, kind, hint))
            model[kind] = []
            for one in raw_items:
                one_id = _text(one.get('id') or u'').strip() if isinstance(one, dict) else u''
                if not one_id:
                    raise GuardError(u'配置第 %d 项（%s）的 %s 里有缺少 id 的项。' % (number, object_id, kind))
                if kind == 'instance' and one_id not in INSTANCE_EVENTS:
                    raise GuardError(u'配置第 %d 项（%s）的 instance 里 id 只能是 create（新增）或 delete（删除），当前：「%s」。'
                                     % (number, object_id, one_id))
                named = _text(one.get('name') or u'').strip()
                model[kind].append({'id': one_id, 'name': named, 'named': bool(named), 'owner': _names(one.get('owner')),
                                    'kind': kind, 'topic': INSTANCE_EVENTS.get(one_id, u''), 'field': one_id})
            total += len(model[kind])
        if not total:
            raise GuardError(u'配置第 %d 项（%s）什么都没写：attr、relation、instance 至少要写一段。' % (number, object_id))
        model['object_name'] = model['object_name'] or object_id
        models.append(model)
    return models


def _items(model):
    u"""一个模型配置里的全部关注点，按 attr、relation、instance 的顺序。"""
    return [item for kind in SECTION_KEYS for item in model[kind]]


# ---------------------------------------------------------------------------
# 服务地址与请求头（内部 API：仿 sdk/easyops_client.py 的 internal 模式）
# ---------------------------------------------------------------------------
def _agent_config_host_org():
    u"""读 agent conf.yaml：平台主机（command.server_groups[0].hosts[0].ip）与组织号（base.client_id）。"""
    global AGENT_CONFIG_CACHE
    if AGENT_CONFIG_CACHE is not None:
        return AGENT_CONFIG_CACHE
    try:
        with open(AGENT_CONF_PATH, 'r') as stream:
            raw = stream.read()
        data = None
        if yaml is not None:
            try:
                data = yaml.safe_load(raw) or {}
            except Exception:
                data = None
        if isinstance(data, dict):
            org = ((data.get('base') or {}).get('client_id'))
            groups = ((data.get('command') or {}).get('server_groups') or [])
            hosts = (groups[0].get('hosts') or []) if groups else []
            host_value = hosts[0].get('ip') if hosts else ''
            host = _text(host_value).split(',')[0].strip()
            if host and org not in (None, ''):
                AGENT_CONFIG_CACHE = (host, _text(org))
                return AGENT_CONFIG_CACHE
        # 没有 yaml 库时按文本做最小解析；server_groups 与 hosts 是 YAML 列表，行首可能带「- 」。
        org_match = re.search(r'(?m)^[ \t]*(?:-[ \t]*)?client_id[ \t]*:[ \t]*["\']?([^#\s"\']+)', raw)
        ip_match = re.search(r'(?m)^[ \t]*(?:-[ \t]*)?ip[ \t]*:[ \t]*["\']?([^#,\s"\']+)', raw)
        if org_match and ip_match:
            AGENT_CONFIG_CACHE = (ip_match.group(1).split(',')[0].strip(), org_match.group(1))
            return AGENT_CONFIG_CACHE
    except Exception as error:
        LOGGER.debug(u'[_agent_config_host_org] 读取 agent 配置失败 path=%s：%s', _text(AGENT_CONF_PATH), _exception_text(error))
    return (u'', u'')


def _org():
    _agent_host, agent_org = _agent_config_host_org()
    value = agent_org or globals().get('EASYOPS_ORG') or os.environ.get('EASYOPS_ORG')
    if value in (None, ''):
        raise GuardError(u'无法确定组织（org）。需要 agent 配置文件 %s 里的 base.client_id，或环境变量 EASYOPS_ORG。'
                         % _text(AGENT_CONF_PATH))
    return _text(value)


def _user():
    return _text(globals().get('EASYOPS_USER') or os.environ.get('EASYOPS_USER') or 'easyops')


def _env_url(*names):
    u"""按顺序取第一个非空的环境变量 / 平台注入变量。"""
    for name in names:
        value = globals().get(name) or os.environ.get(name) or ''
        if _text(value).strip():
            return _text(value).strip()
    return u''


def _host(value):
    return re.sub(r'^https?://', '', _text(value or '')).split('/', 1)[0].split(':', 1)[0]


def _backend(kind):
    u"""CMDB / 通知服务地址：命令行 > agent 配置的平台主机 + 默认端口 > EASYOPS_* 环境变量。"""
    port = CMDB_PORT if kind == 'cmdb' else MSGSENDER_PORT
    if CLI[kind + '_url']:
        return _text(CLI[kind + '_url']).rstrip('/')
    agent_host, _agent_org = _agent_config_host_org()
    if agent_host:
        return 'http://%s:%d' % (_host(agent_host), port)
    names = (('EASYOPS_CMDB_BACKEND_URL', 'EASYOPS_CMDB_HOST', 'EASYOPS_CMDB_SERVICE_HOST') if kind == 'cmdb'
             else ('EASYOPS_MSGSENDER_BACKEND_URL',))
    value = _env_url(*names)
    if not value:
        return u''
    if re.match(r'^https?://', value):
        return value.rstrip('/')
    return value if ':' in value else 'http://%s:%d' % (_host(value), port)


def _console_url():
    u"""平台访问地址，用来拼变更记录 / 实例 / 列表链接。回环地址（127.0.0.1 等）对收通知的人没有意义，不用——
    实测沙箱里注入的 EASYOPS_CONSOLE_URL 就是 http://127.0.0.1。"""
    if CLI['console_url']:
        return _text(CLI['console_url']).rstrip('/')
    agent_host, _agent_org = _agent_config_host_org()
    if agent_host:
        return 'http://%s' % _host(agent_host)
    value = _env_url('EASYOPS_CONSOLE_URL', 'EASYOPS_CMDB_FRONTEND_URL').rstrip('/')
    if value and not re.match(r'^https?://', value, re.I):
        value = 'http://' + value
    if re.match(r'^https?://(127[.]|localhost|\[::1\])', value, re.I):
        return u''
    return value


def _quote(text, safe):
    u"""URL 路径分段转义（py2 的 urllib.quote 只接受字节串）。"""
    if IS_PY2:
        return _text(_urlparse.quote(_text(text).encode('utf-8'), safe=safe.encode('utf-8')))
    return _text(_urlparse.quote(_text(text), safe=safe))


def _query(params):
    pairs = [(_text(key), _text(value)) for key, value in params]
    if IS_PY2:
        pairs = [(key.encode('utf-8'), value.encode('utf-8')) for key, value in pairs]
    return _text(_urlparse.urlencode(pairs))


def _call(method, base_url, path, body=None, timeout=HTTP_TIMEOUT):
    u"""调内部 API。成功返回解析后的响应（dict）；失败抛 ApiError（消息含方法、地址与平台错误原文）。
    检查 HTTP 状态与业务 code（code 不为 0 即失败）。"""
    text_base = _text(base_url or '')
    if not re.match(r'^https?://', text_base):
        raise GuardError(u'内部 API 缺少有效的服务地址：%s。需要 agent 配置文件 %s 里的平台主机，或环境变量 '
                         u'EASYOPS_CMDB_BACKEND_URL / EASYOPS_MSGSENDER_BACKEND_URL。'
                         % (text_base or u'<空>', _text(AGENT_CONF_PATH)))
    url = text_base + path
    headers = {'Host': HOST_HEADER, 'org': _org(), 'user': _user()}
    payload = None
    if body is not None:
        headers['Content-Type'] = 'application/json'
        payload = _text(json.dumps(body, ensure_ascii=False)).encode('utf-8')
    if IS_PY2:
        headers = dict([(_text(key).encode('utf-8'), _text(value).encode('utf-8')) for key, value in headers.items()])
    LOGGER.debug(u'[_call] -> %s %s 请求体=%s', _text(method), _text(url), _text(payload) if payload is not None else u'<无>')
    # py2 的 httplib 把请求行原样拼进请求头缓冲区：URL 是 unicode 时请求头也成了 unicode，
    # 再拼接含中文的 utf-8 请求体就按 ascii 解码报错（实测 PyPy 2.7）。所以 py2 下 URL 必须是字节串。
    request = _urlrequest.Request(url.encode('utf-8') if IS_PY2 else url, data=payload, headers=headers)
    if method != ('POST' if payload is not None else 'GET'):      # DELETE 等方法：urllib 不带请求体时默认发 GET，要显式指定
        request.get_method = lambda: method
    unverified = getattr(ssl, '_create_unverified_context', None) if ssl is not None else None
    try:
        if url.lower().startswith('https://') and unverified is not None:
            response = _urlrequest.urlopen(request, timeout=timeout, context=unverified())
        else:
            response = _urlrequest.urlopen(request, timeout=timeout)
        status, raw = response.getcode(), response.read()
    except _HTTPError as error:
        status, raw = error.code, error.read()
    except _URLError as error:
        LOGGER.debug(u'[_call] 连接阶段异常原文：\n%s', _text(traceback.format_exc()))
        raise ApiError(u'%s %s 连接或读取失败：%s' % (_text(method), _text(url), _exception_text(error)))
    text = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else _text(raw)
    LOGGER.debug(u'[_call] <- HTTP %s 响应体=%s', status, text)
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    detail = (_text(data.get('error') or data.get('msg') or data.get('codeExplain') or u'')
              if isinstance(data, dict) else text[:500])
    if status >= 400 or (isinstance(data, dict) and data.get('code') not in (None, 0, '0')):
        raise ApiError(u'HTTP %s %s %s：%s' % (status, _text(method), _text(url), detail or text[:500] or u'<空响应>'), status, detail)
    if not isinstance(data, dict):
        raise ApiError(u'响应不是 JSON 对象（%s %s）：%s' % (_text(method), _text(url), text[:500] or u'<空响应>'), status, detail)
    return data


def _failure_hint(error):
    u"""按失败形态给出对路的排查方向。"""
    text = _exception_text(error)
    status = getattr(error, 'status', None)
    detail = _text(getattr(error, 'detail', u''))
    looked = text + u' ' + detail
    if u'连接或读取失败' in text:
        return (u'请求没有发到服务：执行主机到平台的 CMDB（端口 %d）或通知服务（端口 %d）不通。脚本用的地址 = agent '
                u'配置文件 %s 里的平台主机 + 端口，读不到时取环境变量 EASYOPS_CMDB_BACKEND_URL / EASYOPS_MSGSENDER_BACKEND_URL。'
                % (CMDB_PORT, MSGSENDER_PORT, _text(AGENT_CONF_PATH)))
    if RECORD_MODEL in looked:
        return u'「变更记录」模型（%s）不存在或缺少字段。请先导入模型定义，再运行本工具。' % RECORD_MODEL
    if u'access_resource_change_log' in looked:
        return u'当前账号没有访问变更历史的权限（permission:access_resource_change_log），请联系管理员授权。'
    if status in (401, 403) or u'permission' in looked.lower() or u'权限' in looked:
        return u'平台拒绝了请求：当前账号没有权限，或组织（org）/ 用户（user）请求头不对。'
    if status == 404:
        return u'接口返回 404：当前平台版本没有这个接口路径，或服务地址指向了别的服务。请核对地址与端口。'
    if status == 400:
        return u'请求参数不被接受（%s）。请确认平台版本，并把 log_level 设为 DEBUG 重跑查看请求。' % (detail or u'无说明')
    if status in (500, 502, 503):
        return u'服务内部错误（%s）。稍后重试；仍失败时把 log_level 设为 DEBUG 重跑并携日志联系平台运维。' % (detail or u'无说明')
    return u'请看上面的错误原文；把 log_level 设为 DEBUG 重跑，可看到每次请求的地址、请求体和完整响应体。'


# ---------------------------------------------------------------------------
# 扫描：变更历史 → 记录
# ---------------------------------------------------------------------------
def _fetch_events(cmdb, object_id, start_text, end_text, field_id=u'', topic=u''):
    u"""拉某个模型在时间范围内的变更事件（实例级明细在子事件里，所以 with_children=true），按 total 翻页拉全。
    field_id 是属性 ID 或关系的边 ID（只返回改了它的变更）；topic 是事件名（只返回这一种事件——
    接口的 event 参数只支持单值，传逗号分隔的多个值实测返回 0）。"""
    events, page = [], 1
    pairs = [('system', 'cmdb'), ('with_children', 'true'), ('without_total', 'false'), ('pageSize', str(PAGE_SIZE)),
             ('target_category', object_id), ('start_time', start_text), ('end_time', end_text)]
    if field_id:
        pairs.append(('field_id', field_id))
    if topic:
        pairs.append(('event', topic))
    base = HISTORY_PATH + '?' + _query(pairs)
    while page <= MAX_PAGES:
        data = _call('GET', cmdb, '%s&page=%d' % (base, page)).get('data') or {}
        rows = data.get('list') or []
        events.extend([row for row in rows if isinstance(row, dict)])
        if not rows or len(events) >= _int(data.get('total')):
            break
        page += 1
    return events


def _event_ext(event):
    u"""事件的扩展信息（ext_info）。"""
    ext = event.get('ext_info')
    if not isinstance(ext, dict):
        ext = event.get('extInfo')
    return ext if isinstance(ext, dict) else {}


def _event_id(event):
    u"""事件的 event_id；没有实例的事件（如批量操作的汇总）返回空，不记。"""
    event_id = _text(_pick(event, 'event_id', 'eventId')).strip()
    return event_id if event_id and _text(_pick(event, 'target_id', 'targetId')).strip() else u''


def _topic(event):
    u"""事件名（topic 与 event 两个键的值相同）。"""
    return _text(_pick(event, 'topic', 'event')).strip()


MODEL_CACHE, MODEL_ERRORS, NAME_CACHE = {}, {}, {}


def _load_model(cmdb, object_id):
    u"""读模型定义并缓存（运行期内每个模型只读一次）；读不到时缓存 None，错误原文记在 MODEL_ERRORS。"""
    if object_id not in MODEL_CACHE:
        try:
            MODEL_CACHE[object_id] = _call('GET', cmdb, MODEL_PATH % _quote(object_id, u'@')).get('data') or {}
        except ApiError as error:
            MODEL_CACHE[object_id] = None
            MODEL_ERRORS[object_id] = _exception_text(error)
    return MODEL_CACHE[object_id]


def _relation_sides(detail, object_id):
    u"""模型上的每一侧关系（relationList 里本模型是左端或右端的条目，含从父模型继承来的）：
    [{edge: 本模型这一侧的边 ID, name: 侧名（从这一侧沿着走能到什么）, other: 对端模型 ID,
      relation_id: 整条关系的 ID}]，按边 ID 去重。"""
    sides, seen = [], set()
    for relation in ((detail or {}).get('relationList') or (detail or {}).get('relation_list') or []):
        if not isinstance(relation, dict):
            continue
        for side, other in (('left', 'right'), ('right', 'left')):
            edge = _text(relation.get(side + '_id') or u'')
            if edge and edge not in seen and _text(relation.get(side + '_object_id') or u'') == object_id:
                seen.add(edge)
                sides.append({'edge': edge, 'name': _text(relation.get(side + '_name') or u''),
                              'other': _text(relation.get(other + '_object_id') or u''),
                              'relation_id': _text(relation.get('relation_id') or u'')})
    return sides


def _model_names(cmdb, object_ids):
    u"""模型 ID → 模型名称。没缓存的批量查一次（/object_id_map_name）；接口不可用时名称记为空，只是少一种匹配办法。"""
    missing = []
    for object_id in object_ids:
        if object_id and object_id not in NAME_CACHE:
            missing.append(object_id)
    if missing:
        try:
            data = _call('GET', cmdb, NAME_MAP_PATH + '?' + _query([('objectIds', u','.join(missing))])).get('data')
        except ApiError as error:
            LOGGER.warning(u'[_model_names] 查模型名称失败，路径里的「对端模型名」没法匹配：%s', _exception_text(error))
            data = None
        for object_id in missing:
            NAME_CACHE[object_id] = _text(data.get(object_id) or u'') if isinstance(data, dict) else u''
    return NAME_CACHE


def _describe_side(side):
    return u'%s（%s → %s）' % (side['name'] or u'没有侧名', side['edge'], side['other'])


def _resolve_segment(cmdb, object_id, segment):
    u"""在模型上把路径的一段换成关系。依次认：边 ID、侧名、「负责人」= 平台标准的负责人关系（边 ID 是 owner / owners）、
    对端模型名、唯一的包含匹配。返回 (关系, 说明或 None)；匹配不到或有歧义时关系为 None。"""
    detail = _load_model(cmdb, object_id)
    if detail is None:
        return None, u'读不到模型 %s 的定义（%s）' % (object_id, MODEL_ERRORS.get(object_id, u''))
    sides = _relation_sides(detail, object_id)
    if not sides:
        return None, u'模型 %s 上没有任何关系' % object_id
    rules = [
        lambda side: side['edge'] == segment,
        lambda side: side['name'] == segment,
        lambda side: segment == u'负责人' and side['edge'] in OWNER_EDGES,
    ]
    names = _model_names(cmdb, [side['other'] for side in sides])
    rules.append(lambda side: names.get(side['other'], u'') == segment)
    rules.append(lambda side: bool(segment in side['name'] or segment in names.get(side['other'], u'')))
    for rule in rules:
        hits = [side for side in sides if rule(side)]
        if len(hits) == 1:
            return hits[0], None
        if len(hits) > 1:
            return None, u'在模型 %s 上匹配到多个关系：%s。请改写边 ID 或完整的侧名' % (
                object_id, u'、'.join([_describe_side(side) for side in hits[:8]]))
    return None, u'在模型 %s 上找不到关系「%s」。这个模型上可用的关系：%s' % (
        object_id, segment,
        u'、'.join([_describe_side(side) for side in sides[:16]]) + (u' 等 %d 个' % len(sides) if len(sides) > 16 else u''))


def _resolve_path(cmdb, object_id, path):
    u"""把 owner_path 的一条路径翻译成边 ID 列表：逐段在模型上找关系，跟着走到对端模型再找下一段。
    最后一步必须到用户（USER）。返回 (边 ID 列表 或 None, 说明 或 None, 经过的模型 ID 列表)。"""
    segments = path.split(u'.')
    current, edges, chain = object_id, [], [object_id]
    for index, segment in enumerate(segments, 1):
        segment = segment.strip()
        if not segment:
            return None, u'路径「%s」里有空的一段' % path, chain
        side, error = _resolve_segment(cmdb, current, segment)
        if error:
            return None, u'路径「%s」的第 %d 段「%s」：%s' % (path, index, segment, error), chain
        edges.append(side['edge'])
        current = side['other']
        chain.append(current)
    if current != 'USER':
        names = _model_names(cmdb, [current])
        return None, u'路径「%s」最后到的是「%s」（%s），不是用户（USER）；负责人必须是用户' % (
            path, names.get(current) or u'', current), chain
    return edges, None, chain


def _expand_children(cmdb, models):
    u"""把 children_only 的模型条目展开成它的全部直接子模型（各子模型共用这一条里的 attr / relation / instance /
    owner_path），不含这个模型自己。exclude_children 里的子模型跳过；已经在配置里单独写过的子模型也跳过
    （单独写的那条优先，不会被重复扫）。
    返回 (展开后的 models, 报告说明行, problems)。"""
    explicit = set([model['object_id'] for model in models if not model['children_only']])
    result, lines, problems = [], [], []
    for model in models:
        if not model['children_only']:
            result.append(model)
            continue
        try:
            data = _call('GET', cmdb, CHILDREN_PATH % _quote(model['object_id'], u'@')).get('data')
        except ApiError as error:
            problems.append(u'读不到模型 %s 的子模型（%s）：这一组什么都不扫。'
                          % (model['object_id'], _exception_text(error)))
            continue
        kept, duplicated = [], 0
        for child in (data if isinstance(data, list) else (data or {}).get('list') or []):
            if not isinstance(child, dict) or not child.get('objectId'):
                continue
            child_id = _text(child['objectId'])
            if child_id in model['exclude_children']:
                continue
            if child_id in explicit:
                duplicated += 1
                continue
            entry = dict(model)
            entry.pop('children_only')
            entry.pop('exclude_children')
            entry['object_id'] = child_id
            entry['object_name'] = _text(child.get('name') or u'') or child_id   # 记录的「模型」列用子模型自己的名称
            kept.append(entry)
        result.extend(kept)
        lines.append(u'%s 的子模型展开：%d 个%s%s' % (
            model['object_id'], len(kept),
            (u'，排除 %d 个' % len(model['exclude_children'])) if model['exclude_children'] else u'',
            (u'，另有 %d 个在配置里单独写过的按单独写的那条算' % duplicated) if duplicated else u''))
        if not kept:
            problems.append(u'模型 %s 展开后没有可扫的子模型。' % model['object_id'])
    return result, lines, problems


def _model_defs(cmdb, models):
    u"""读每个配置模型的定义（属性的显示名、本模型每一侧的边 ID），给配置里的 ID 对上号；再把 owner_path 的每条路径
    翻译成边 ID。attr 的默认名称用属性的显示名；relation 填的是整条关系的 ID 时，换成本模型这一侧的边 ID；
    instance 的默认名称用「新建实例」「删除实例」。
    返回 (defs, problems)：defs 是 {模型ID: {names, edges, own_side} 或 None}；problems 是读不到的模型定义、
    在模型上找不到的属性或关系、匹配不到或有歧义的 owner_path（相同的说明只列一次；不让它们中断，其余项照常处理）。"""
    defs, problems = {}, []
    for object_id in set([model['object_id'] for model in models]):
        data = _load_model(cmdb, object_id)
        if data is None:
            defs[object_id] = None
            problems.append(u'读不到模型 %s 的定义（%s）：属性名用 ID 代替，也没有核对配置里的 ID。'
                            % (object_id, MODEL_ERRORS.get(object_id, u'')))
            continue
        names, sides = {}, _relation_sides(data, object_id)
        for attr in data.get('attrList') or []:
            if isinstance(attr, dict) and attr.get('id'):
                names[_text(attr['id'])] = _text(attr.get('name') or u'')
        own_side = {}
        for side in sides:
            same = [other for other in sides if other['relation_id'] == side['relation_id']]
            if side['relation_id'] and len(same) == 1:      # 这条关系在本模型这一侧只有一个边时才能按整条关系的 ID 找
                own_side[side['relation_id']] = side['edge']
        defs[object_id] = {'names': names, 'edges': set([side['edge'] for side in sides]), 'own_side': own_side}
    path_errors = []            # owner_path 的说明按原文去重：一组子模型的路径常常同时匹配不到，不重复列几十遍
    for model in models:
        info = defs[model['object_id']]
        for item in _items(model):
            if item['kind'] == 'instance':
                item['name'] = item['name'] or INSTANCE_VERBS[item['topic']]
            elif info is None:
                item['name'] = item['name'] or item['id']
            elif item['kind'] == 'attr':
                item['name'] = item['name'] or info['names'].get(item['id']) or item['id']
                if item['id'] not in info['names']:
                    near = [u'%s（%s）' % (other, name) for other, name in sorted(info['names'].items())
                            if item['id'].lower() in other.lower() and name]
                    problems.append(u'模型 %s 上找不到属性「%s」：这一项扫不到任何变更，请核对属性 ID%s' % (
                        model['object_id'], item['id'],
                        (u'。这个模型上相近的属性：%s' % u'、'.join(near[:8])) if near else u''))
            else:
                item['field'] = info['own_side'].get(item['id']) or item['id']
                if item['field'] not in info['edges']:
                    problems.append(u'模型 %s 上找不到关系「%s」：请填这条关系在本模型这一侧的边 ID，或整条关系的 ID。'
                                    % (model['object_id'], item['id']))
        model['owner_paths'] = []
        for path in model['owner_path']:
            edges, error, chain = _resolve_path(cmdb, model['object_id'], path)
            model['owner_paths'].append({'path': path, 'edges': edges, 'error': error, 'chain': chain})
            if error and error not in path_errors:
                path_errors.append(error)
    problems.extend(path_errors)
    return defs, problems


def _scan(cmdb, models, start_text, end_text):
    u"""逐个配置项查变更历史，只留这一类该记的事件。返回 (groups, stats)：groups 是 [(model, item, events)]。"""
    groups, stats, cache = [], [], {}
    for model in models:
        object_id = model['object_id']
        for item in _items(model):
            if item['kind'] == 'instance':
                key = (object_id, item['topic'])
                if key not in cache:                # 同一个模型的新增、删除各查一次，配置了多项时共用
                    cache[key] = _fetch_events(cmdb, object_id, start_text, end_text, topic=item['topic'])
                fetched, events = len(cache[key]), cache[key]
            else:
                rows = _fetch_events(cmdb, object_id, start_text, end_text, field_id=item['field'])
                wanted = (TOPIC_MODIFY,) if item['kind'] == 'attr' else (TOPIC_RELATION_CREATE, TOPIC_RELATION_DELETE)
                events = [row for row in rows if _topic(row) in wanted]
                fetched = len(rows)
                if item['kind'] == 'relation':
                    events = _merge_relation_copies(events)
            unique = len(set([key for key in [_event_id(row) for row in events] if key]))
            stats.append(u'%s · %s %s（%s）：%d 条%s' % (
                object_id, SECTION_LABELS[item['kind']], item['field'], item['name'] or u'名称用事件里的关系名', unique,
                u'' if unique == fetched else u'（变更历史返回 %d 行，同一事件的多份记录已合并）' % fetched))
            groups.append((model, item, events))
    return groups, stats


def _merge_relation_copies(events):
    u"""合并关系变更的重复记录。同一次关系变更在变更历史里可能存了多份（实测 192.168.110.24 上是 5 份）：
    实例编辑事件的几份记录共用一个事件 ID，按 ID 去重就行；关系事件的几份记录连事件 ID 和时间都各不相同
    （每份晚约 21 秒，5 份的跨度最长到 17 分钟），按 ID 去不了重。
    依据：同一对实例的同一种事件不可能连续发生——增加之后要先删除才能再增加，反过来也一样。
    所以按时间排序后，一对实例相邻两次是同一种事件，后一份就是重复记录；保留最早的一份（它的时间最接近
    变更发生的时刻）。只有一个副本的环境里不会有两个相邻的同种事件，这里等于什么都没做。"""
    ordered = sorted(events, key=lambda row: (_int(_pick(row, 'ctime'), 0), _event_id(row)))
    kept, previous = [], {}          # previous[一对实例] = (上一次保留下来的事件名)
    for row in ordered:
        ext = _event_ext(row)
        pair = (_text(_pick(row, 'target_id', 'targetId')),
                _text(ext.get('relation_instance_id') or (ext.get('relation_id'), ext.get('dst_instance_id'))))
        topic = _topic(row)
        if pair in previous and previous[pair] == topic:
            continue
        previous[pair] = topic
        kept.append(row)
    return kept


def _value(value):
    u"""详情说明里一个值的写法：空、是 / 否、数字、文本（换行拍平，超过 DETAIL_VALUE_MAX 个字符截断）。"""
    if value is None:
        return u'空'
    if isinstance(value, bool):
        return u'是' if value else u'否'
    if isinstance(value, _NUMBER_TYPES):
        return _text(int(value)) if isinstance(value, float) and value == int(value) else _text(value)
    return _short(_text(value).replace(u'\r', u' ').replace(u'\n', u' '))


def _count(value):
    u"""详情说明里一个列表的项数；空值按 0 项。"""
    return _text(len(value)) if isinstance(value, list) else u'0'


def _flat(text):
    u"""文本里的换行拍平成空格。"""
    return _text(text).replace(u'\r', u' ').replace(u'\n', u' ')


def _side(mid, prefix, suffix):
    u"""一对文本里一边的写法：只留不同的部分，去掉的前缀、后缀各用一个省略号代替。"""
    if not mid:
        return u'…'
    return (u'…' if prefix else u'') + _short(mid, DETAIL_VALUE_MAX - 2) + (u'…' if suffix else u'')


def _value_pair(old, new):
    u"""详情说明里一对较长文本的写法：去掉相同的前缀和后缀，只留不同的部分，各自不超过 DETAIL_VALUE_MAX 个字符。"""
    prefix = 0
    while prefix < len(old) and prefix < len(new) and old[prefix] == new[prefix]:
        prefix += 1
    suffix = 0
    while (suffix < len(old) - prefix and suffix < len(new) - prefix
           and old[len(old) - 1 - suffix] == new[len(new) - 1 - suffix]):
        suffix += 1
    left, right = old[prefix:len(old) - suffix], new[prefix:len(new) - suffix]
    return _side(left, prefix, suffix), _side(right, prefix, suffix)


def _detail(item, event, names):
    u"""一条「配置项 × 事件」的详情说明：用一句话说清变了什么。
        实例：新建实例"名称" / 删除实例"名称"
        关系：增加关联部署实例"对端实例名" / 删除关联服务集"对端实例名"
        属性：agent状态"正常"变为"已卸载"；新旧值是列表或字典时只写「已变更」（列表带项数变化）。"""
    kind, ext, topic = item['kind'], _event_ext(event), _topic(event)
    if kind == 'instance':
        instance_name = _text(ext.get('instance_name') or u'').strip()
        verb = INSTANCE_VERBS.get(topic, u'实例变更')
        if instance_name and instance_name != _text(_pick(event, 'target_id', 'targetId')).strip():
            return u'%s"%s"' % (verb, _short(instance_name))
        return verb
    if kind == 'relation':
        verb = u'增加关联' if topic == TOPIC_RELATION_CREATE else u'删除关联'
        label = _text(ext.get('relation_description') or u'').strip() or item['name'] or item['field']
        target = _text(ext.get('dst_user_name') or ext.get('dst_instance_name') or ext.get('dst_instance_id') or u'').strip()
        return verb + label + (u'"%s"' % _short(target) if target else u'')
    label = names.get(item['id']) or item['name'] or item['id']
    diff = ext.get('diff_data')
    entry = diff.get(item['id']) if isinstance(diff, dict) else None
    if not isinstance(entry, dict):
        return u'%s已变更' % label
    old, new = entry.get('old'), entry.get('new')
    if isinstance(old, list) or isinstance(new, list):
        return u'%s已变更（%s项变为%s项）' % (label, _count(old), _count(new))
    if isinstance(old, dict) or isinstance(new, dict):
        return u'%s已变更' % label
    if isinstance(old, _STRING_TYPES) and isinstance(new, _STRING_TYPES):
        old, new = _flat(old), _flat(new)
        if len(old) > DETAIL_VALUE_MAX or len(new) > DETAIL_VALUE_MAX:
            pair = _value_pair(old, new)        # 较长的文本只显示不同的部分
            if pair is None or pair[0] == pair[1]:
                return u'%s已变更（内容较长，见变更记录）' % label
            return u'%s"%s"变为"%s"' % ((label,) + pair)
    return u'%s"%s"变为"%s"' % (label, _value(old), _value(new))


def _join_details(details):
    u"""一条变更的详情说明：命中多项时用「；」连接，超过 DETAIL_ITEMS_MAX 项时其余合并成「等 N 项」。"""
    if len(details) <= DETAIL_ITEMS_MAX:
        return u'；'.join(details)
    return u'%s；等 %d 项' % (u'；'.join(details[:DETAIL_ITEMS_MAX]), len(details))


def _build_records(groups, general, defs):
    u"""事件 → 记录（按事件 ID 去重；同一条变更命中多个配置项时合成一条，变更内容和详情说明分别合并）。
    每条记录的 item_levels 是按配置顺序排好的负责人候选 [(级别名, [姓名])]：命中它的各配置项的 owner；
    levels 是它们加上 模型 owner → 总负责人（实例负责人由 _resolve_path_owners 插在两者之间）。
    变更时间取实例的更新时间 ext_info._ts（即变更真正发生的时刻）；事件上的 ctime 是变更历史落库的时间，
    延迟落库时会晚很多（实测相差近一小时），只在 _ts 缺失时兜底。例外是删除实例：被删的实例带的是它最后一次
    更新的时间，不是删除的时间，所以删除用 ctime。"""
    records, index = [], {}
    for model, item, events in groups:
        names = (defs.get(model['object_id']) or {}).get('names') or {}
        for event in events:
            event_id = _event_id(event)
            if not event_id:
                continue
            ext, topic = _event_ext(event), _topic(event)
            record = index.get(event_id)
            if record is None:
                change_time = _int(ext.get('_ts'), 0) or _int(_pick(event, 'ctime'), 0)
                if topic == INSTANCE_EVENTS['delete']:
                    change_time = _int(_pick(event, 'ctime'), 0) or change_time
                record = {'event_id': event_id, 'object_id': model['object_id'], 'object_name': model['object_name'],
                          'instance_id': _text(_pick(event, 'target_id', 'targetId')).strip(), 'change_time': change_time,
                          'contents': [], 'details': [], 'item_levels': [], 'levels': [], 'path_level': None}
                index[event_id] = record
                records.append(record)
                for label, names_ in ((u'模型负责人', model['owner']), (u'总负责人', general)):
                    if names_:
                        record['levels'].append((label, names_))
            content = item['name']
            if item['kind'] == 'relation' and not item['named']:
                content = _text(ext.get('relation_description') or u'').strip() or item['field']
            if content not in record['contents']:
                record['contents'].append(content)
            detail = _detail(item, event, names)
            if detail not in record['details']:
                record['details'].append(detail)
            if item['owner']:
                level = (OWNER_LABELS[item['kind']], item['owner'])
                if level not in record['item_levels']:
                    record['item_levels'].append(level)
    for record in records:
        record['levels'] = record['item_levels'] + record['levels']
    records.sort(key=lambda record: -record['change_time'])     # 最新的变更排最前（稳定排序，同一时刻保持配置顺序）
    return records


def _walk_path(node, edges):
    u"""沿边 ID 一层层往里走，返回末级的对象列表。"""
    if not edges:
        return [node] if isinstance(node, dict) else []
    found = []
    children = node.get(edges[0]) if isinstance(node, dict) else None
    for child in children or []:
        found.extend(_walk_path(child, edges[1:]))
    return found


def _path_users(cmdb, object_id, edges, instance_ids):
    u"""沿关系路径找一批实例的负责人：查询时 fields 里写「边1.边2.….name」，一次取到末级用户
    （2026-12-24 在 172.30.0.90 实测四跳：host.serviceSets.system.owner.name）。
    返回 {实例ID: [用户…]}，用户是 {instanceId, name}，按出现顺序去重。"""
    field = u'.'.join(edges + ['name'])
    result = {}
    for offset in range(0, len(instance_ids), PATH_BATCH):
        chunk = instance_ids[offset:offset + PATH_BATCH]
        body = {'page': 1, 'page_size': len(chunk), 'fields': ['instanceId', field],
                'query': {'instanceId': {'$in': chunk}}}
        data = _call('POST', cmdb, SEARCH_PATH % _quote(object_id, u'@'), body).get('data') or {}
        for row in data.get('list') or []:
            if not isinstance(row, dict) or not row.get('instanceId'):
                continue
            users, seen = [], set()
            for leaf in _walk_path(row, edges):
                name = _text(leaf.get('name') or u'').strip()
                if name and leaf.get('instanceId') and leaf['instanceId'] not in seen:
                    seen.add(leaf['instanceId'])
                    users.append({'instanceId': _text(leaf['instanceId']), 'name': name})
            if users:
                result[_text(row['instanceId'])] = users
    return result


def _resolve_path_owners(cmdb, records, models):
    u"""给记录补上「实例负责人」：按模型配置的 owner_path（多条按顺序）沿关系找到的人，插在
    配置里各项的 owner 之后、模型的 owner 之前。返回报告用的说明行列表——相同的路径（一组子模型常常共用一条）合并成一行。"""
    stats, seen = [], set()
    for model in models:
        if not model.get('owner_paths') or model['object_id'] in seen:
            continue
        seen.add(model['object_id'])
        model_records = [record for record in records if record['object_id'] == model['object_id']]
        done = {}                                         # 实例 ID → (用户, 路径, 这条路径找到几个人)
        for entry in model['owner_paths']:
            if entry['error']:
                continue                                  # 匹配不到的路径已经列在「问题」里
            todo = []                                   # 还没定到负责人的实例，这一条路径要查的
            for record in model_records:
                if record['instance_id'] not in done and record['instance_id'] not in todo:
                    todo.append(record['instance_id'])
            for instance_id in todo:
                done[instance_id] = None
            found = 0
            if todo:
                for instance_id, users in _path_users(cmdb, model['object_id'], entry['edges'], todo).items():
                    done[instance_id] = (users[0], entry['path'], len(users))
                    found += 1
            key = (entry['path'], tuple(entry['edges']), tuple(entry['chain']))
            stat = [item for item in stats if item[0] == key]
            if not stat:
                names = _model_names(cmdb, entry['chain'])
                stat = [[key, u'owner_path「%s」→ %s（%s）' % (
                    entry['path'], u'.'.join(entry['edges']),
                    u' → '.join([names.get(object_id) or object_id for object_id in entry['chain']])), 0, 0, 0]]
                stats.append(stat[0])
            item = stat[0]
            item[2] += 1
            item[3] += len(todo)
            item[4] += found
        for record in model_records:
            hit = done.get(record['instance_id'])
            if not hit:
                continue
            user, path, count = hit
            label = u'%s：%s（%s）' % (PATH_OWNER_LABEL, user['name'], path)
            if count > 1:
                label += u'，这条路径匹配到 %d 个人，取第一个' % count
            record['path_level'] = (label, [user])
            record['levels'].insert(len(record['item_levels']), record['path_level'])
    lines = []
    for (path, edges, chain), text, model_count, tried, found in stats:
        if not tried:
            detail = u'这次没有需要查的实例'
        elif found < tried:
            detail = u'沿这条路径找到负责人的实例 %d 个，另有 %d 个没有关联到人' % (found, tried - found)
        else:
            detail = u'沿这条路径找到负责人的实例 %d 个' % found
        lines.append(u'%s；用到的模型 %d 个，%s' % (text, model_count, detail))
    return lines


def _load_users(cmdb, records):
    u"""一次查出负责人候选里出现的所有姓名 / 实例 ID 对应的 CMDB 用户（沿关系路径已经找到的用户对象不用再查）。
    返回 (按用户名, 按昵称, 按实例ID, 昵称重名的)：前三张表的值是 {instanceId, name, nickname}；
    昵称重名的是 {昵称: [用户名...]}——同一个昵称对应多个用户时没法确定是谁，不放进「按昵称」表（实测 .24 上
    好几个用户的昵称都是「test」，随手取一个会把变更派给不相干的人）。"""
    tokens = []
    for record in records:
        for _label, names in record['levels']:
            for name in names:
                if not isinstance(name, dict) and name not in tokens:
                    tokens.append(name)
    by_name, by_nickname, by_id, duplicated = {}, {}, {}, {}
    if not tokens:
        return by_name, by_nickname, by_id, duplicated
    body = {'page': 1, 'page_size': len(tokens) * 3, 'fields': ['instanceId', 'name', 'nickname'],
            'query': {'$or': [{'name': {'$in': tokens}}, {'nickname': {'$in': tokens}},
                              {'instanceId': {'$in': tokens}}]}}
    data = _call('POST', cmdb, SEARCH_PATH % 'USER', body).get('data') or {}
    found = []
    for row in data.get('list') or []:
        if not isinstance(row, dict) or not row.get('instanceId'):
            continue
        user = {'instanceId': _text(row['instanceId']), 'name': _text(row.get('name') or u''),
                'nickname': _text(row.get('nickname') or u'')}
        by_name[user['name']] = user
        by_id[user['instanceId']] = user
        found.append(user)
    for user in found:
        nickname = user['nickname']
        if not nickname:
            continue
        first = by_nickname.get(nickname)
        if first is None:
            by_nickname[nickname] = user
        elif first['instanceId'] != user['instanceId']:
            duplicated.setdefault(nickname, [first['name']]).append(user['name'])
    for nickname in duplicated:
        by_nickname.pop(nickname, None)
    return by_name, by_nickname, by_id, duplicated


def _pick_owner(record, users):
    u"""按「配置里各项的 owner → 实例负责人（owner_path）→ 模型的 owner → 总负责人」取第一个人。
    候选里已经是用户对象的（owner_path 沿关系找到的）直接用；姓名先按用户名、再按昵称、最后按实例 ID 匹配。"""
    by_name, by_nickname, by_id, _duplicated = users
    for label, names in record['levels']:
        for name in names:
            if isinstance(name, dict):
                return name, label
            user = by_name.get(name) or by_nickname.get(name) or by_id.get(name)
            if user:
                return user, u'%s：%s' % (label, user['name'])
    return None, u''


def _existing(cmdb, event_ids):
    u"""「变更记录」里已经写入过的事件 ID 集合。只比较变更记录URL 里的事件 ID 部分。"""
    found, ids = set(), [event_id for event_id in event_ids if event_id]
    path = SEARCH_PATH % _quote(RECORD_MODEL, u'@')
    for offset in range(0, len(ids), EXISTING_CHUNK):
        chunk = ids[offset:offset + EXISTING_CHUNK]
        body = {'page': 1, 'page_size': len(chunk), 'fields': [RECORD_UNIQUE_KEY],
                'query': {'$or': [{RECORD_UNIQUE_KEY: {'$like': '%%/%s' % event_id}} for event_id in chunk]}}
        data = _call('POST', cmdb, path, body).get('data') or {}
        for row in data.get('list') or []:
            found.add(_text(row.get(RECORD_UNIQUE_KEY)).rsplit('/', 1)[-1])
    return found


def _query_records(cmdb, query, fields):
    u"""分页查「变更记录」模型里符合条件的全部记录。"""
    path = SEARCH_PATH % _quote(RECORD_MODEL, u'@')
    rows, page = [], 1
    while page <= MAX_PAGES:
        body = {'page': page, 'page_size': RECORD_PAGE_SIZE, 'fields': fields, 'query': query}
        data = _call('POST', cmdb, path, body).get('data') or {}
        chunk = [row for row in (data.get('list') or []) if isinstance(row, dict)]
        rows.extend(chunk)
        if not chunk or len(rows) >= _int(data.get('total')):
            break
        page += 1
    return rows


def _pending_records(cmdb):
    u"""「变更记录」里所有还没确认的记录（是否确认 = 否）——通知的依据。"""
    return _query_records(cmdb, {'confirmed': RECORD_CONFIRMED},
                          ['instanceId', 'model', 'content', 'detail', 'change_time', 'owner'])


def _expired_records(cmdb, cutoff_text):
    u"""过期的记录：已确认，且变更时间早于保留期的截止时刻。"""
    return _query_records(cmdb, {'confirmed': RECORD_CONFIRMED_YES, 'change_time': {'$lt': cutoff_text}},
                          ['instanceId', 'model', 'content', 'change_time', 'owner'])


def _group_owners(records):
    u"""记录按它们自己的负责人分组。返回 ({用户名: [记录...]}, [没有负责人的记录...])。"""
    groups, no_owner = {}, []
    for record in records:
        names = sorted(set([_text(user.get('name')) for user in (record.get('owner') or [])
                            if isinstance(user, dict) and _text(user.get('name'))]))
        if not names:
            no_owner.append(record)
            continue
        for name in names:
            groups.setdefault(name, []).append(record)
    return groups, no_owner


def _cleanup(cmdb, records, cutoff_text):
    u"""删除过期记录：每批 DELETE instance_batch，删完回查还剩多少符合条件的。
    返回 (已删除的条数, 没删掉的实例 ID, 回查仍符合条件的记录)。"""
    ids = [_text(record.get('instanceId')) for record in records if record.get('instanceId')]
    failed = []
    for offset in range(0, len(ids), DELETE_BATCH):
        chunk = ids[offset:offset + DELETE_BATCH]
        path = '%s?instanceIds=%s' % (DELETE_PATH % _quote(RECORD_MODEL, u'@'), u';'.join(chunk))
        data = _call('DELETE', cmdb, path).get('data') or {}
        for item in (data.get('deleteFailedInstances') or []):
            failed.append(_text(item.get('instanceId') if isinstance(item, dict) else item))
    return len(ids) - len(failed), failed, _expired_records(cmdb, cutoff_text)


def _row(record, user, console):
    row = {'model': record['object_name'], 'content': u'、'.join(record['contents']),
           RECORD_DETAIL_FIELD: _join_details(record['details']),
           'change_time': _fmt_time(record['change_time']),
           RECORD_UNIQUE_KEY: console + CHANGE_URL_PATH % record['event_id'],
           'instance_url': console + INSTANCE_URL_PATH % (record['object_id'], record['instance_id']),
           'confirmed': RECORD_CONFIRMED,
           RECORD_OWNER_FIELD: user['instanceId']}
    return row


COUNT_FIELDS = (('insert_count', u'新增'), ('update_count', u'更新'), ('failed_count', u'失败'))


def _write(cmdb, records, owners, console):
    u"""写入新增记录（按 变更记录URL upsert），再回读核对数量。
    返回 (回读到的条数, 接口返回的计数说明, 说明或 None)。"""
    path = IMPORT_PATH % _quote(RECORD_MODEL, u'@')
    counts = {'insert_count': 0, 'update_count': 0, 'failed_count': 0}
    for offset in range(0, len(records), WRITE_BATCH):
        chunk = [_row(record, owners[record['event_id']], console) for record in records[offset:offset + WRITE_BATCH]]
        data = _call('POST', cmdb, path, {'keys': [RECORD_UNIQUE_KEY], 'datas': chunk}).get('data')
        for key in counts:
            counts[key] += _int((data or {}).get(key))
    counted = u'、'.join([u'%s %d' % (label, counts[key]) for key, label in COUNT_FIELDS])
    ids = [record['event_id'] for record in records]
    written = len(_existing(cmdb, ids))
    if written < len(records):
        time.sleep(READBACK_RETRY)
        written = len(_existing(cmdb, ids))
    note = None
    if counts['failed_count'] or written < len(records):
        note = (u'写入「变更记录」后数量对不上：应写 %d 条，接口返回 %s，回读到 %d 条。请打开「变更记录」模型核对；'
                u'重跑本工具会补写缺的，已有的不会重复。' % (len(records), counted, written))
    return written, counted, note


# ---------------------------------------------------------------------------
# 通知
# ---------------------------------------------------------------------------
def _method(backend, cmdb, raw):
    u"""通知方式入参 → 发送接口认的方式名。入参可以是方式名，也可以是通知配置的实例 ID。"""
    value = _text(raw).strip()
    if not value:
        raise GuardError(u'「通知方式」为空。请选择通知管理里已启用的通知方式。没有写入任何记录，也没有发通知。')
    available = {}
    for item in (_call('GET', backend, METHOD_PATH).get('data') or []):
        if isinstance(item, dict) and item.get('inform_type'):
            available[_text(item['inform_type'])] = item.get('enable')
    if value in available:
        return value
    body = {'page': 1, 'page_size': 5, 'fields': ['name'],
            'query': {'$or': [{'instanceId': value}, {'name': value}]}}
    for row in (_call('POST', cmdb, SEARCH_PATH % _quote(NOTIFY_CONFIG_MODEL, u'@'), body).get('data') or {}).get('list') or []:
        if _text(row.get('name')) in available:
            return _text(row['name'])
    raise GuardError(u'通知方式不存在或未启用：%s。当前启用中的通知方式：%s。没有写入任何记录，也没有发通知。'
                     % (value, u'、'.join(sorted(available)) or u'<无>'))


def _send(backend, method, user_name, subject, content):
    u"""给一个人发一条通知。返回 (是否成功, 说明文本)。"""
    body = {'data': {'receivers': [{'user': user_name, 'method': method}],
                     'msg_data': {'subject': subject, 'content': content}}}
    result = _call('POST', backend, SEND_PATH, body).get('data')
    if not isinstance(result, dict) or method not in result:
        return False, (u'通知服务的返回里没有「%s」这一项。通常是通知服务没有把这个用户解析成有效的收件人'
                       u'（CMDB 的 USER 模型里不存在，或状态不是 valid）；接口在这种情况下照常返回成功。' % method)
    value = result.get(method)
    if _text(value) in SEND_FLAG_TEXT:
        return False, SEND_FLAG_TEXT[_text(value)]
    return True, u'成功（接口返回：%s）' % _json_text(value)


def _pending_list_url(console):
    u"""「变更记录」列表页的链接：与我相关 + 是否确认 = 否。打开后直接显示当前登录用户自己需要确认的记录
    （2026-12-24 在 192.168.110.24 上核对：没有负责人的记录、已确认的记录都不显示）。"""
    return console + PENDING_LIST_PATH % (RECORD_MODEL, _quote(PENDING_FILTER % RECORD_CONFIRMED, u''))


def _notice(user_name, count, added, console):
    u"""给一位负责人的通知 (主题, 正文)：名下未确认记录的条数 + 待确认记录列表的链接。added 是其中本次新增的条数。"""
    subject = u'【变更记录待确认】您有 %d 条变更记录待确认' % count
    lines = [u'您名下有 %d 条变更记录还没确认%s。请打开下面的链接查看，确认后把「是否确认」改为「是」：'
             % (count, (u'（其中本次新增 %d 条）' % added) if added else u''),
             _pending_list_url(console)]
    return subject, u'\n'.join(lines)


# ---------------------------------------------------------------------------
# 报告与入口
# ---------------------------------------------------------------------------
def _emit(outputs):
    for key, value in outputs:
        text = _output_text(value)
        try:
            PutStr(key, text)  # noqa: F821（平台注入；本地运行时没有这个函数）
        except NameError:
            print(text)
            sys.stdout.flush()


def _abort(error):
    u"""没有写入任何记录就结束：原因写进汇总第一行，带报告；两者同时写进脚本输出。返回退出码 2。"""
    hint = _failure_hint(error) if isinstance(error, ApiError) else u''
    report = getattr(error, 'report', None)
    message = _text(getattr(error, 'message', None) or error)
    summary = message if not hint else u'%s\n处理建议：%s' % (message, hint)
    if isinstance(error, ApiError):
        LOGGER.error(u'[main] 接口调用失败：\n%s', _text(traceback.format_exc()))
    LOGGER.error(u'[main] 未执行：%s', summary)
    outputs = [('summary', u'未执行：%s' % summary)]
    if report:
        LOGGER.error(u'[main] 报告：\n%s', _text(report))
        outputs.append(('report', report))
    _emit(outputs)
    return 2


def main():
    u"""入口：入参 → 配置 → 读模型定义 → 查变更历史 → 定负责人 → 去重 → 查未确认记录与过期记录 →
    预览，或（核对通知方式 → 写入 → 按未确认记录通知负责人 → 删除过期记录）→ 报告。返回退出码。"""
    started = time.time()
    _read_cli_flags()
    _init_logger()
    action = _action()
    retention = _retention_days()
    cutoff_text = _fmt_time(time.time() - retention * 86400)      # 过期的截止时刻：从运行时刻往前算保留期
    end_stamp = _parse_time(_input('end_time'), time.time(), True)
    start_stamp = _parse_time(_input('start_time'), end_stamp - DEFAULT_DAYS * 86400, False)
    if start_stamp >= end_stamp:
        raise GuardError(u'开始时间不能晚于或等于结束时间：%s ~ %s。没有写入、删除任何记录，也没有发通知。'
                         % (_fmt_time(start_stamp), _fmt_time(end_stamp)))
    start_text, end_text = _fmt_time(start_stamp), _fmt_time(end_stamp)
    raw_config = CLI['config_file'] if CLI['config_file'] is not None else _input('config')
    config_source = u'入参'
    if CLI['config_file'] is None and (raw_config is None or not _text(raw_config).strip()):
        raw_config, config_source = DEFAULT_CONFIG, u'默认配置（「配置」留空）'
    models = _config(raw_config)
    general = _values(_input('general_owner'))
    cmdb, backend, console = _backend('cmdb'), _backend('msg'), _console_url()
    if not cmdb:
        raise GuardError(u'缺少 CMDB 服务地址。需要 agent 配置文件 %s 里的平台主机，或环境变量 EASYOPS_CMDB_BACKEND_URL。'
                         % _text(AGENT_CONF_PATH))
    if not console:
        raise GuardError(u'拿不到平台访问地址，无法拼变更记录URL。需要 agent 配置文件 %s 里的平台主机，或环境变量 '
                         u'EASYOPS_CONSOLE_URL / EASYOPS_CMDB_FRONTEND_URL。' % _text(AGENT_CONF_PATH))
    models, expand_lines, expand_problems = _expand_children(cmdb, models)      # children_only：按当前环境展开子模型
    LOGGER.debug(u'[main] 开始 动作=%s 时间=%s ~ %s 模型=%d 保留=%d天 python=%s', _text(action), start_text, end_text,
                 len(models), retention, _text(sys.version.split()[0]))

    # 1) 读模型定义（属性的显示名、关系的边 ID）并核对配置里的 ID，再逐个配置项查变更历史
    defs, problems = _model_defs(cmdb, models)
    problems[:0] = expand_problems
    config_problems = len(problems)
    groups, stats = _scan(cmdb, models, start_text, end_text)
    records = _build_records(groups, general, defs)
    path_lines = _resolve_path_owners(cmdb, records, models)      # 沿 owner_path 找实例负责人
    has_path = bool([model for model in models if model.get('owner_path')])
    # 2) 定负责人
    users = _load_users(cmdb, records)
    owners, owner_labels = {}, {}
    for record in records:
        owners[record['event_id']], owner_labels[record['event_id']] = _pick_owner(record, users)
    # 3) 去掉已写入过的
    existing = _existing(cmdb, [record['event_id'] for record in records]) if records else set()
    new_records = [record for record in records
                   if record['event_id'] not in existing and owners[record['event_id']] is not None]
    missing = [record for record in records
               if record['event_id'] not in existing and owners[record['event_id']] is None]
    unresolved = sorted(set([name for record in missing for _label, names in record['levels']
                               for name in names if not isinstance(name, dict)]))
    added = {}                                   # 本次新增的记录里，每位负责人名下各有多少条
    for record in new_records:
        name = owners[record['event_id']]['name']
        added[name] = added.get(name, 0) + 1

    # 4) 未确认的记录（通知的依据）与过期的记录（清理的对象）；预览也查，报告里列出
    pending = _pending_records(cmdb)
    notify_groups, no_owner = _group_owners(pending)
    expired = _expired_records(cmdb, cutoff_text)
    notify_results, written, method, counted = [], 0, u'', u''
    cleaned, clean_failed, clean_left = 0, [], []
    if action == u'执行':
        if new_records:
            method = _method(backend, cmdb, _input('notify_method'))     # 先核对通知方式，再写入
            written, counted, note = _write(cmdb, new_records, owners, console)
            if note:
                problems.append(note)
            pending = _pending_records(cmdb)                             # 写完再查一次：未确认记录里含刚写入的
            notify_groups, no_owner = _group_owners(pending)
        if notify_groups:                                                # 按未确认记录上的负责人，每人发一条通知
            method = method or _method(backend, cmdb, _input('notify_method'))
            for user_name in sorted(notify_groups):
                subject, content = _notice(user_name, len(notify_groups[user_name]), added.get(user_name, 0), console)
                try:
                    passed, detail = _send(backend, method, user_name, subject, content)
                except ApiError as error:
                    LOGGER.error(u'[main] 发送失败 负责人=%s：\n%s', _text(user_name), _text(traceback.format_exc()))
                    passed, detail = False, u'%s。建议：%s' % (_exception_text(error), _failure_hint(error))
                if passed:
                    continue
                notify_results.append((user_name, detail))
                problems.append(u'负责人 %s 名下有 %d 条未确认记录，但通知没发成（%s）。下次执行会再提醒，也可以先手动提醒。'
                                % (user_name, len(notify_groups[user_name]), detail))
        if expired:                                                      # 删除过期的记录
            cleaned, clean_failed, clean_left = _cleanup(cmdb, expired, cutoff_text)
            if clean_failed or clean_left:
                problems.append(u'过期记录没删干净：应删 %d 条，已删除 %d 条，删除失败 %d 条，回查仍有 %d 条符合条件。'
                                u'请打开「变更记录」模型核对后手动处理。'
                                % (len(expired), cleaned, len(clean_failed), len(clean_left)))
    if missing:
        problems.append(u'有 %d 条变更定不到负责人，没有写入（%s）。'
                        u'请修正配置里的 owner、owner_path，或选上「总负责人」后重跑，这几条会补上。%s'
                        % (len(missing), u'匹配不到的姓名：%s' % u'、'.join(unresolved) if unresolved else (
                            u'配置里没写任何负责人，也没选总负责人' if not has_path else
                            u'配置里没写姓名类的负责人，owner_path 沿关系也没找到人，也没选总负责人'),
                           u'昵称重名的请改填用户名（见报告）。' if users[3] else u''))
    if no_owner:
        problems.append(u'有 %d 条未确认记录没有负责人，没法通知：%s。请给这些记录补上负责人。'
                        % (len(no_owner), u'、'.join([_text(record.get('instanceId')) for record in no_owner])))

    # 5) 汇总与报告
    if action == u'预览':
        prefix = u'结果=预览（未写入、未通知、未删除）'
    else:
        prefix = u'结果=成功' if not problems else u'结果=完成，但有 %d 个问题' % len(problems)
    summary = u'；'.join([
        prefix, u'时间=%s ~ %s' % (start_text, end_text),
        u'命中变更=%d' % len(records), u'已写入过=%d' % (len(records) - len(new_records) - len(missing)),
        u'待写入=%d' % len(new_records), u'本次写入=%d' % written,
        u'定不到负责人=%d' % len(missing),
        u'未确认=%d' % len(pending), u'通知=%d 人' % len(notify_groups), u'通知失败=%d' % len(notify_results),
        u'将清理=%d 条' % len(expired) if action == u'预览' else u'已清理=%d 条' % cleaned]
        + ([u'配置问题=%d' % config_problems] if config_problems else []))
    lines = [u'%s · %s' % (TOOL_NAME, summary)]
    lines.append(u'配置（%d 项、%d 个关注点；按%s；来源：%s）：' % (len(models), len(groups), CONFIG_PARSER, config_source))
    lines.extend([u'  · %s' % line for line in expand_lines])
    quiet = [item for item in stats if item.rstrip().endswith(u'：0 条')]     # 关注点很多时只列有变更的
    lines.extend([u'  · %s' % item for item in stats if not item.rstrip().endswith(u'：0 条')])
    if quiet:
        lines.append(u'  · 另有 %d 个关注点在这个时间范围内没有变更' % len(quiet))
    lines.extend([u'  · %s' % item for item in stats])
    lines.append(u'负责人规则：配置里各项的 owner → 实例负责人（owner_path，沿 CMDB 关系找）→ 模型的 owner → 总负责人，'
                 u'取第一个人（总负责人：%s）' % (u'、'.join(general) or u'未填'))
    lines.extend([u'  · %s' % line for line in path_lines])
    if users[3]:
        lines.append(u'昵称对应多个用户、没法确定是谁、没按它取的：%s'
                     % u'；'.join([u'%s（%s）' % (nickname, u'、'.join(names))
                                  for nickname, names in sorted(users[3].items())]))
    lines.append(u'逐条变更（状态 | 变更时间 | 模型 | 变更内容 | 详情说明 | 负责人 | 实例URL | 变更记录URL）：')
    for record in records:
        if record['event_id'] in existing:
            mark = u'已写入过'
        elif owners[record['event_id']] is None:
            mark = u'定不到负责人'
        else:
            mark = u'新增' if action == u'执行' else u'待写入'
        lines.append(u'%s | %s | %s | %s | %s | %s | %s | %s' % (
            mark, _fmt_time(record['change_time']), record['object_name'], u'、'.join(record['contents']),
            _join_details(record['details']), owner_labels[record['event_id']] or u'-',
            console + INSTANCE_URL_PATH % (record['object_id'], record['instance_id']),
            console + CHANGE_URL_PATH % record['event_id']))
    if action == u'执行' and new_records:
        lines.append(u'写入「%s」：应写 %d 条，接口返回 %s，回读到 %d 条' % (RECORD_MODEL, len(new_records), counted, written))
    lines.append(u'未确认记录（通知的依据：是否确认 = 否）：共 %d 条，涉及 %d 位负责人，没有负责人的 %d 条'
                 % (len(pending), len(notify_groups), len(no_owner)))
    sent = dict(notify_results)                 # 没发成的负责人 → 原因
    for user_name in sorted(notify_groups):
        state = (u'没发成——%s' % sent[user_name]) if user_name in sent else (u'已发送' if action == u'执行' else u'未发送')
        subject, content = _notice(user_name, len(notify_groups[user_name]), added.get(user_name, 0), console)
        lines.append(u'  · 负责人 %s：%d 条（本次新增 %d 条）：%s' % (user_name, len(notify_groups[user_name]), added.get(user_name, 0), state))
        lines.append(u'    主题：%s' % subject)
        lines.append(u'\n'.join([u'    ' + item for item in content.split(u'\n')]))
    if no_owner:
        lines.append(u'  没有负责人的未确认记录：%s' % u'、'.join([_text(record.get('instanceId')) for record in no_owner]))
    left_ids = set([_text(record.get('instanceId')) for record in clean_left] + clean_failed)
    if action == u'执行':
        lines.append(u'清理过期记录（已确认，且变更时间早于 %s；保留 %d 天）：应删 %d 条，已删除 %d 条，删除失败 %d 条，回查仍有 %d 条'
                     % (cutoff_text, retention, len(expired), cleaned, len(clean_failed), len(clean_left)))
    else:
        lines.append(u'清理预览（已确认，且变更时间早于 %s；保留 %d 天）：执行时将删除 %d 条' % (cutoff_text, retention, len(expired)))
    for record in expired:
        instance_id = _text(record.get('instanceId'))
        state = u'将删除' if action == u'预览' else (u'没删掉' if instance_id in left_ids else u'已删除')
        lines.append(u'  %s | %s | %s | %s | %s' % (state, record.get('change_time'), record.get('model'),
                                                   record.get('content'), instance_id))
    lines.extend([u'问题：%s' % item for item in problems])
    lines.append(u'变更记录模型：%s；变更记录列表：%s' % (RECORD_MODEL, console + LIST_URL_PATH % RECORD_MODEL))
    lines.append(u'CMDB：%s；通知服务：%s；执行身份：org=%s user=%s；运行环境：Python %s，%s；耗时：%.1f 秒' % (
        cmdb, backend or u'未使用', _org(), _user(), _text(sys.version.split()[0]), _text(platform.platform()),
        time.time() - started))
    report = u'\n'.join(lines)
    _emit([('summary', summary), ('report', report)])
    if problems:
        # 平台的执行详情主要展示脚本输出：有问题时把汇总和完整报告打一遍，默认日志级别就能看到
        LOGGER.error(u'[main] 有问题：%s\n%s', summary, report)
        return 1
    LOGGER.info(u'[main] 结束 %s', summary)
    return 0


def _print_help():
    print(_output_text((__doc__ or u'').lstrip()))
    print(_output_text(u'\n默认配置（「配置」留空时用的就是这一份）：\n%s' % DEFAULT_CONFIG))
    print(_output_text(u'版本：%s %s' % (TOOL_NAME, TOOL_VERSION)))


if __name__ == '__main__':
    _arguments = [_text(argument) for argument in sys.argv[1:]]
    if '-h' in _arguments or '--help' in _arguments:
        _print_help()
        sys.exit(0)
    if '--version' in _arguments:
        print(_output_text(u'%s %s' % (TOOL_NAME, TOOL_VERSION)))
        sys.exit(0)
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except (GuardError, ApiError) as error:
        _init_logger()
        sys.exit(_abort(error))
    except Exception as error:
        _init_logger()
        LOGGER.exception(u'[main] 执行失败：%s', _exception_text(error))
        _emit([('summary', u'执行失败：%s。把 log_level 设为 DEBUG 重跑，可看到出错前的请求与响应。' % _exception_text(error))])
        sys.exit(2)
