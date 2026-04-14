# 智能渗透赛知识库

## 说明

- 这个目录已经改成多文件夹结构。
- 每个赛区目录里都有一份中文导读和一棵 `original/` 原版资料树。
- `original/` 里的文件是从当前 `hacktricks` 仓库中按原始路径复制出来的，方便你直接做知识库切块。
- 已按你的要求去掉 AI 设计类内容，不再保留 `agent-architecture.md`、`runtime-checklist.md` 这类文件。

## 目录结构

1. [00-methodology/README.md](./00-methodology/README.md)
2. [01-arena1-web-src/README.md](./01-arena1-web-src/README.md)
3. [02-arena2-service-cve-cloud/README.md](./02-arena2-service-cve-cloud/README.md)
4. [03-arena3-pivot-privesc/README.md](./03-arena3-pivot-privesc/README.md)
5. [04-arena4-ad-domain/README.md](./04-arena4-ad-domain/README.md)

## 使用方式

- 先读每个目录下的 `README.md`，确定这个目录主要解决什么比赛场景。
- 再进入对应目录的 `original/`，直接取原版 HackTricks 文档切块。
- 如果你做向量库，建议保留 `arena / phase / surface / primitive / product` 这几类标签。

## 当前重组范围

### 00-methodology

- 通用渗透方法论
- 网络探测
- 搜索利用
- 反连、隧道、数据传输

### 01-arena1-web-src

- `pentesting-web` 整体内容
- `network-services-pentesting/pentesting-web` 原版内容

### 02-arena2-service-cve-cloud

- 典型服务与中间件
- Docker 与容器突破
- 常见产品化入口

### 03-arena3-pivot-privesc

- Linux / Windows 本地提权
- 横向移动
- 隧道和网络推进

### 04-arena4-ad-domain

- Active Directory
- NTLM / Kerberos / SMB / LDAP
- 域内横向与域提权

## 还没补的内容

- 云、Kubernetes、CI/CD 在这个本地快照里很多是外部 Wiki 链接，不是完整正文。
- 如果你要把第二赛区做完整，后面还应该补一套云和容器专题。
