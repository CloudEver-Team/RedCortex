# HowToHunt AI 原版精选

这个文件夹只包含从原版 `HowToHunt` 中筛出来、相对更适合本次“智能渗透赛”且更适合直接喂给 AI 的原文副本。

## 选择原则

保留：

- 纯 Markdown 文本，AI 容易消化
- 主流 Web 漏洞、认证授权、业务逻辑、API、配置失误
- 以步骤、方法、测试点为主的原文
- 对第一赛区最有帮助，对第二赛区部分有帮助的内容

剔除：

- 图片脑图、PDF、纯链接集合
- 主要依赖公网 dork、Shodan、Google、Twitter 搜情报的内容
- 只有一两句经验、信息密度太低的条目
- 对第三、第四赛区帮助很弱的外网侦察型内容

## 这包更适合哪些赛区

最适合：

- 第一赛区：Web 漏洞与 SRC 风格题
- 第二赛区：部分 API / 配置 / 组件 / 云误配置题

帮助有限：

- 第三赛区：多步攻击、复杂网络、权限维持
- 第四赛区：基础域渗透、AD、Kerberos、ACL、ADCS

原因很简单：原版 `HowToHunt` 本身就偏 Web Bug Bounty，不是内网和域渗透库。

## 已收录的内容

### 方法论与检查

- `CheckList/Web-Application-Pentesting-checklist.md`
- `Web_Source_Review/codereviewtips.md`
- `API_Testing/Hidden_API_Functionality_Exposure.md`
- `API_Testing/Reverse_Engineer_an_API.md`

### Web 核心漏洞

- `SQLi/SQL_Injection.md`
- `XSS/Xss.md`
- `XSS/XSS_Bypass.md`
- `XSS/Bypass_CSP.md`
- `XSS/post_message_xss.md`
- `SSRF/SSRF.md`
- `SSRF/Blind_SSRF.md`
- `XXE/XXE_Methods.md`
- `File_Upload/file_upload.md`
- `IDOR/IDOR.md`
- `CSRF/CSRF.md`
- `CSRF/Cross_Site_Request_Forgery_Bypass.md`
- `CORS/CORS.md`
- `CORS/CORS_Bypasses.md`
- `HTML_Injection/HTML_Injection_on_password_reset_page.md`
- `Status_Code_Bypass/403Bypass.md`
- `Host-Header/Host-Header.md`

### 认证、授权、会话、业务逻辑

- `Authentication_Bypass/2FA_Bypasses.md`
- `Authentication_Bypass/OTP_Bypass.md`
- `Broken_Auth_And_Session_Management/Session_based_bugs.md`
- `JWT/JWT.md`
- `OAuth/OAuth 2.0 Hunting Methodology.md`
- `SAML/SAML.md`
- `Password_Reset_Functionality/Password_Reset_Flaws_by_Sm4rty.md`
- `Password_Reset_Functionality/Password_Reset_Token_Leakage.md`
- `Password_Reset_Functionality/Account_Takeover_By_Password_Reset_Functionality.md`
- `Sign_Up_Functionality/Hunting_for_bugs_in_signup_feature.md`
- `Account_Takeovers_Methodologies/Account_Takeovers_Methods.md`
- `Weak_Password_Policy/Weak_password_policy.md`
- `Rate_limit/README.md`
- `Rate_limit/RateLimitBypass.md`
- `Race_Condition/race_conditions.md`

### 配置与组件误用

- `Misconfigurations/Default_Credential_and_admin_panel.md`
- `Misconfigurations/Docker.md`
- `Misconfigurations/S3-Bucket_Misconfig.md`

## 明确没有收录的典型内容

下面这几类我故意没有放进来：

- `Recon/*`
- `Sensitive_Info_Leaks/Github*`
- `Sensitive_Info_Leaks/Google_Dorks.md`
- `Sensitive_Info_Leaks/Shodan_cve_dorks.md`
- `GraphQL/GraphQL.md`
- `JIRA/README.md`
- `MFA_Bypasses/README.md`
- `Status_Code_Bypass/README.md`
- 各类 `.png`、`.pdf`

原因分别是：

- 太依赖公网情报，不贴合隔离比赛环境
- 主要是外链索引，不是可直接投喂的知识正文
- 信息密度太低，容易给 AI 造成噪音

## 使用建议

- 如果你要直接喂 AI，优先从这个文件夹开始，而不是整个原仓库。
- 第一赛区可以直接把这里按题型抽取给 AI。
- 第二赛区只建议复用这里的 API、配置、认证、组件误用部分。
- 第三和第四赛区不要只依赖这个精选包，还需要额外补内网和域渗透资料。

## 说明

本目录里的文件都是从原仓库复制过来的原文，没有改写内容，只做了筛选。
