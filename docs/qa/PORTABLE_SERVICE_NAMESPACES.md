# 加固服务内的登记存储命名空间核验

2026-12-12，基于隔离分支41b9c0e，补齐数据库直接备份、验证及元数据脚本在ProtectSystem=strict/ReadWritePaths环境中的存储核验。私有配置schema1、原路径/命名空间和31子目录inode约束、凭据丢失拒绝及持久挂载要求保持。

## 改动

固定读取器原来用findmnt观察到的最深挂载点与原登记挂载点完全相等。systemd会为严格只读系统及写入例外创建同一文件系统的绑定挂载，正确目录也可能因此被拒绝。对已固定inode的命名空间，新实现从实际目录FD的mnt_id选择准确mountinfo条目，验证设备号、ext4/xfs类型、文件系统相对子树与原挂载下的预期位置完全一致，并读取固定Root udev记录核对唯一UUID及filesystem用途。

原命名空间inode、全部目录inode、持久mount单元和私有环境一致性仍核验。启动准备阶段尚无namespace inode时，仍使用原持久挂载发现；已登记目录消失时不向祖先目录回退，不创建或接管替代目录。读取器不需要放宽PrivateDevices、NoNewPrivileges、只读范围或能力集；备份脚本继续通过原进程FD锚点执行I/O，Compose继续保存持久逻辑路径。

新增七项普通FD/元数据单元检查覆盖原挂载、准确只读/可写bind、同设备外来子树、错设备/类型/UUID、重复或丢失记录、元数据链接/可写和命名空间丢失拒绝。挂载和udev事实为明确合成夹具；实际内核证据来自下面的独立来宾，不能相互替代。本机30项中28通过、2因Root准备条件跳过。

## 两布局真实原生验收

| 来宾 | 布局 | 实际结果 |
| --- | --- | --- |
| db-service-local-retention.lvew5qyi | 系统盘上的两个登记命名空间 | Root30零跳过；六库真实加固备份/校验/元数据、原六库隔离恢复、首次/重复/真实重启通过，正常关机 |
| db-service-separate-filesystems.7vwjeqbq | 两个专用QA ext4虚拟盘 | 同上，另实际卸载备份文件系统后拒绝且无根盘旁路，重新挂载后恢复 |

每台均验证同一129来源和157介质、七个准确镜像native ID/摘要别名及持久Compose路径。真实Root服务保留ProtectSystem=strict、PrivateTmp/PrivateDevices、NoNewPrivileges、AF_UNIX和原受限能力，按准确backupRoot给予写入例外，逐个运行PostgreSQL、MariaDB、MongoDB、SQL Server、Valkey和Valkey7.2的实际备份、验证和非空SHA256元数据读取；SQL Server先创建专用QA用户数据库与表。严格只读服务仍能核验身份，实际写入得到EROFS；外来bind被拒绝，退出后原存储核验恢复。

随后重新执行原六库实际恢复、替换备份/缺失运行源拒绝并保留原数据、Authentik文件恢复、bootstrap重复保持、31目录与私有凭据丢失拒绝、原实际启动前置拒绝和停止可用性。真实独立重启后两个boot ID不同、四份私有配置摘要及PostgreSQL值42保持，所有依赖健康，来源/介质与基础镜像保持，正常关机并确认进程结束。

两台均使用8CPU/64GiB，64GiB来宾按顺序运行；50GiB稀疏系统盘、分离布局两个40GiB虚拟盘是QA条件，不是产品最低配置。组件70GiB启动/20GiB运行和WhaleDeck整包80GiB启动门槛保持。虚拟盘不算物理独立备份。[机器证据](portable-service-namespaces-20261212.json)包含准确运行文件摘要、原始日志SHA和实际范围。

## 保留的失败与剩余整合

第一轮QA介质误带两份本机字节码，业务开始前ACPI正常关机；第二轮已启动Docker后仍要求网络接口只有lo，私有网桥触发测试入口拒绝，改为验证无PCI/virtio网络设备、无默认路由并保持独立QMP的-net none证明；第三轮三个真实服务已通过，但空SQL Server无用户数据库，验证明确拒绝没有完整备份代次，补专用业务夹具后两份新来宾整轮通过。原磁盘、日志、输入和失败记录全部保留，未放宽产品核验或将原失败改记通过。原诊断脚本的旧journalctl长选项失败只作诊断缺口，不当作内核内存检查成功。

运行代码及测试三文件与上述冻结候选准确一致；本验收文档和机器证据在运行后添加。服务命名空间新能力声明、WhaleDeck不可变依赖/发布/回退前置绑定仍须继续，不能只凭本组件证明完整新主机安装。完整在线拉取、WhaleDeck同版在线/实际无VNIC离线首装/重复/重启、采购业务、真实.NET Agent/BFF/页面、实体工作站及最终master仍未签收。
