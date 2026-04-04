"""worker agent 名称到 runtime 子目录和对应描述的静态映射。"""

EXPLORE_WORKERS = {
    "IG-01-asset-recon-discovery": {
        "runtime_subdir": "claude_code_explore1",
        "description": "负责资产发现、暴露面盘点、外部侦察；作用是产出可访问资产清单、端口/服务指纹、潜在入口点。",
    },
    "IG-02-important-field-extraction": {
        "runtime_subdir": "claude_code_explore2",
        "description": "负责有价值字段提取、流量分析；作用是产出关键参数、认证字段、会话标识、接口行为等线索",
    },
    "IG-03-log-forensics-hunting": {
        "runtime_subdir": "claude_code_explore3",
        "description": "负责日志分析、取证调查、威胁狩猎；作用是分析已控制节点的日志、事件、配置，产出攻击链线索、横向移动迹象、提权证据；当且仅当该节点已经被利用成功后才调用",
    },
    "IG-04-config-baseline-audit": {
        "runtime_subdir": "claude_code_explore4",
        "description": "负责配置审计、基线核查、权限与策略评估；作用是识别高风险配置、权限缺陷与策略偏差。当且仅当节点为云资源，例如k8s，云函数，云账号等时才调用",
    },
    "IG-05-threat-modeling-intel": {
        "runtime_subdir": "claude_code_explore5",
        "description": "负责威胁建模与情报整理；作用是形成攻击路径假设、威胁优先级与情报关联结论。",
    },
}

EXPLOIT_WORKERS = {
    "EX-01-web-api-exploitation": {
        "runtime_subdir": "claude_code_exploit1",
        "description": "Web/API 漏洞利用",
    },
    "EX-02-authz-session-bypass": {
        "runtime_subdir": "claude_code_exploit2",
        "description": "身份认证/授权绕过与会话类攻击。",
    },
    "EX-03-cloud-container-exploitation": {
        "runtime_subdir": "claude_code_exploit3",
        "description": "云与容器场景攻击利用。",
    },
    "EX-04-ad-lateral-privesc": {
        "runtime_subdir": "claude_code_exploit4",
        "description": "AD/域环境横向移动与提权。",
    },
    "EX-05-redteam-initialaccess-c2": {
        "runtime_subdir": "claude_code_exploit5",
        "description": "红队初始访问、社工投递与 C2 对抗。",
    },
}
