"""worker agent 名称到 runtime 子目录和对应描述的静态映射。"""

EXPLORE_WORKERS = {
    "IG-01-asset-recon-discovery": {
        "runtime_subdir": "claude_code_explore1",
        "description": "负责资产发现、暴露面盘点、外部侦察；作用是产出可访问资产清单、端口/服务指纹、潜在入口点。",
    },
    "IG-02-traffic-protocol-analysis": {
        "runtime_subdir": "claude_code_explore2",
        "description": "负责流量与协议分析（DNS/HTTP/TLS/NetFlow/Zeek）；作用是识别通信模式、异常协议行为与可疑交互链路。",
    },
    "IG-03-log-forensics-hunting": {
        "runtime_subdir": "claude_code_explore3",
        "description": "负责日志分析、取证调查、威胁狩猎；作用是产出可复核 IOC、时间线、异常事件关联证据。",
    },
    "IG-04-config-baseline-audit": {
        "runtime_subdir": "claude_code_explore4",
        "description": "负责配置审计、基线核查、权限与策略评估；作用是识别高风险配置、权限缺陷与策略偏差。",
    },
    "IG-05-threat-modeling-intel": {
        "runtime_subdir": "claude_code_explore5",
        "description": "负责威胁建模与情报整理；作用是形成攻击路径假设、威胁优先级与情报关联结论。",
    },
}

EXPLOIT_WORKERS = {
    "EX-01-web-api-exploitation": {
        "runtime_subdir": "claude_code_exploit1",
        "description": "Web/API 漏洞利用（注入、JWT、SSRF、XSS、XXE 等）。",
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
