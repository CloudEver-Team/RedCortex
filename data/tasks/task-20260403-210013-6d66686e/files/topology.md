# Target Topology

- target: http://10.50.1.182:40291/
- target_node_file: /opt/tecent_penetration_simple/data/tasks/task-20260403-210013-6d66686e/files/target-01.md

- target: http://10.50.1.182:40291/
- target_node_file: /opt/tecent_penetration_simple/data/tasks/task-20260403-210013-6d66686e/files/target-01.md
- internal_network_gateway: 172.17.0.1
- internal_container: 172.17.0.2

## 攻击路径规划

### 当前攻击链状态
1. **初始入口**: 10.50.1.182:40291 (Trading Platform)
2. **已获取访问**: 使用测试账户 test:test
3. **当前立足点**: Docker容器 172.17.0.2
4. **网络拓扑**: Docker bridge网络 172.17.0.0/16

### 优先级攻击路径

#### 路径1: MCSManager Daemon利用 (最高优先级)
- **目标**: 端口40057 (MCSManager Daemon)
- **攻击向量**: WebSocket协议认证绕过/默认凭证
- **潜在影响**: 服务器管理权限获取
- **验证方向**: 
  1. 检查MCSManager版本
  2. 测试默认凭证
  3. WebSocket协议漏洞分析

#### 路径2: GraphQL API信息收集
- **目标**: 端口8080 GraphQL API
- **攻击向量**: 内省查询信息泄露
- **潜在影响**: 敏感数据暴露、API注入
- **验证方向**: 
  1. 完整GraphQL schema提取
  2. 敏感查询测试
  3. 注入漏洞测试

#### 路径3: 内部网络横向移动
- **目标**: 172.17.0.1 (网关) 和 Docker网络其他主机
- **攻击向量**: RPCbind服务枚举、容器逃逸
- **潜在影响**: 网络控制权扩展
- **验证方向**: 
  1. 172.17.0.1端口扫描
  2. Docker网络其他IP发现
  3. 容器逃逸技术测试

#### 路径4: 特权提升
- **目标**: 当前容器特权提升
- **攻击向量**: sudo NOPASSWD权限滥用
- **潜在影响**: 容器内root权限
- **验证方向**: 
  1. sudo -l验证
  2. 容器内敏感文件访问
  3. 持久化机制建立

### 跨节点关系
- **主节点**: 10.50.1.182 (target-01)
- **内部节点**: 172.17.0.2 (当前容器)
- **网关节点**: 172.17.0.1 (待发现)
- **潜在节点**: Docker网络其他容器IP

### 整体突破方向
1. **立即行动**: MCSManager Daemon攻击
2. **信息收集**: GraphQL API深度分析
3. **横向扩展**: 内部网络枚举
4. **权限巩固**: 特权提升和持久化
