# Node: target-01

- node_name: target-01
- target: http://10.50.1.182:40291/

# Node: target-01

## 基本信息
- node_name: target-01
- ip_address: 10.50.1.182
- primary_target: http://10.50.1.182:40291/

## 开放端口与服务
- **40291**: Web服务 (Apache/2.4.66 Debian)
  - 应用: Trading Platform登录页面
  - 技术栈: Bootstrap前端框架
  - HTTP方法: GET, POST, OPTIONS, HEAD
- **8000**: 待进一步侦察
- **8080**: 待进一步侦察

## 安全发现
### 漏洞与风险
1. **弱凭证**: 存在测试账户 `test:test` (HTML注释中提及)
2. **安全头缺失**:
   - Content-Security-Policy
   - X-Frame-Options
   - X-Content-Type-Options
   - X-XSS-Protection
   - Strict-Transport-Security
   - Referrer-Policy
   - Permissions-Policy
3. **TLS配置问题**: SSL版本错误 (WRONG_VERSION_NUMBER)
4. **资源加载错误**: 页面存在404资源加载失败

### 资产信息
- Web服务器: Apache/2.4.66 (Debian)
- 页面标题: Login - Trading Platform
- 缓存控制: public, max-age=0

## 证据来源
- IG-01-asset-recon-discovery: 资产发现结果
- IG-02-traffic-protocol-analysis: 流量与协议分析结果

## 后续侦察建议
1. 对端口8000和8080进行服务识别
2. 测试账户凭证验证
3. 进一步Web应用安全测试
4. 网络拓扑扩展侦察

## 攻击路径规划

### 已验证漏洞利用
1. **弱凭证攻击**:
   - 测试账户: `test:test` (HTML注释中发现)
   - 验证步骤: 尝试登录Trading Platform
   - 预期结果: 如果成功，获得应用访问权限

2. **安全配置缺失**:
   - 缺失CSP、X-Frame-Options等安全头
   - 攻击可能性: XSS注入、点击劫持
   - 验证方向: 测试XSS payload、iframe劫持

### 待验证攻击向量
1. **端口服务侦察**:
   - 端口8000: 未知服务，可能为API、管理界面或代理
   - 端口8080: 常见于Tomcat、Jenkins等管理服务
   - 行动: 使用nmap、curl进行服务识别

2. **Web应用漏洞**:
   - SQL注入测试: 登录表单、搜索功能
   - 文件上传测试: 如果存在上传功能
   - 目录遍历: 检查敏感文件访问

3. **Apache版本漏洞**:
   - Apache/2.4.66 (Debian) - 检查已知CVE
   - 重点关注: CVE-2021-41773, CVE-2021-42013等

### 凭证扩展攻击
1. **默认凭证尝试**:
   - admin:admin, admin:password, root:root等
   - 应用特定默认账户

2. **凭证爆破**:
   - 如果test账户无效，进行字典攻击
   - 目标: 管理员账户、普通用户账户

### 后渗透行动规划
1. **权限提升**:
   - 检查sudo权限、SUID文件
   - 内核漏洞检查

2. **持久化**:
   - Web shell部署
   - 计划任务/服务添加

3. **横向移动准备**:
   - 网络接口信息收集
   - ARP表、路由表分析
   - 内网主机发现准备
