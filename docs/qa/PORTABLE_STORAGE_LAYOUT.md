# 可配置数据库存储布局：组件原生验收

2026-12-12。基于实际 WhaleDeck 发布依赖 `5b7ffaf3e9216e47ccab956dadef12f900891e07` 的隔离 `codex/portable-storage` 分支实现；原工作区 main 和运行实例没有切换。这是数据库组件验收，不是 WhaleDeck 通用安装、全量应用业务或实体工作站签收。

## 实现

`bootstrap/storage-layout.py` 在修改配置、凭据和服务前预检规范路径、现有私有环境、Authentik 根、文件系统 UUID 与持久挂载。Root 登记固定于 `/etc/database-platform/storage-layout.json`；不执行环境文件来读取路径，不允许环境或业务请求更换登记位置。运行、备份/持久化根必须互不重叠，也不能覆盖源码、系统、临时目录或 Docker 数据根。

支持明确选择 `local-retention` 的同文件系统留存，以及要求不同 UUID 的 `separate-filesystems`。后者不等于两个独立物理设备。所有实际消费者统一读取登记，包括六个数据库栈、Authentik、备份/恢复/元数据、健康检查及 Docker 启动前置。已有环境但丢失登记时，需要显式 `--initialize-existing`，普通重放拒绝隐式接管。

准备过程固定两个命名空间和 31 个数据库/备份目录的 inode。已准备实例的目录丢失、空目录替换或私有环境丢失均拒绝重建，防止成为“健康的空数据库”。Authentik 实际健康后记录单向初始化状态；身份私有文件丢失不再生成新密钥。两个并发凭据生成进程持有同一目录锁，只有一个能发布初始文件；已有或半套文件不覆盖。既有数据文件不递归改所有者。

Docker 启动前使用 `/usr/local/libexec` 下 Root 控制的检查器，不在开机条件中执行用户所有的源码。Compose 绑定关闭自动创建目录。备份/恢复宿主 I/O 使用验证过的继承目录描述符；Compose 持久配置保留规范逻辑路径。停止操作仅使用固定本地 Docker 名称和 Compose 项目标识，在存储损坏时仍可停止服务。

Valkey 两版本的恢复另外修复了真实测试发现的数据问题：生产开启 AOF 时，直接复制 RDB 后启动可能恢复成空值。现在在有资源和时间上限的无网络、仅 Unix socket 转换容器中先加载快照，再等待 AOF 重写完成；保留原数据到恢复前目录。保留原生 RDB base，严格核对生成的 manifest，分别检查 RDB base 和增量 AOF。固定 Valkey 9 检查器的整个 manifest 分派只识别 Redis RDB 头，因此不能把“整份检查器退出 0”当作唯一依据，也不能通过改成不支持全部原生类型的格式绕过。参考 [Valkey 持久化转换流程](https://valkey.io/topics/persistence/#how-i-can-switch-to-aof-if-im-currently-using-dumprdb-snapshots)和[固定 9.1.2 检查器源码](https://raw.githubusercontent.com/valkey-io/valkey/9.1.2/src/valkey-check-aof.c)。

## 两个干净、无网卡来宾

两个来宾均从同一 Ubuntu Server 26.04 amd64 原始 cloud image 新建系统盘，无桌面，QEMU 实际参数 `-net none -display none`；实际 PID、工作目录、硬件和 QMP running 状态独立核验。两个运行的 124 份组件源码字节完全一致。离线介质包含七个预缓存镜像的 QA 别名，并逐一与原固定镜像的本机镜像身份比对；这不是整个生产发布归档或官方仓库在线拉取的证明。

| 来宾 | 存储与硬件 | 首次、重放、独立重启结果 |
| --- | --- | --- |
| `db-storage-local-retention.7qke1f83` | 系统盘 ext4 内两个分离命名空间，8 CPU / 12 GiB；149 介质文件 | 全部通过；已正常关机，原进程结束 |
| `db-storage-separate-filesystems.sapl2f2j` | 两个额外 40 GiB ext4 文件系统、不同 UUID 和持久 fstab，8 CPU / 64 GiB；150 介质文件 | 全部通过；已正常关机，原进程结束 |

第二轮介质多一个有界 QA 诊断程序，组件源码没有改变。两种来宾内均实际执行：

- 23 个 Python 检查全部通过、零跳过；主环境生成前不允许准备目录。
- 七个镜像身份核验、七份 Compose 持久绑定路径检查，六类数据库和 Authentik 实际健康。
- SQL Server、PostgreSQL、MariaDB、MongoDB、Valkey、Valkey 7.2 的真实备份、删除/改值、恢复、读取 `42`，并检查备份和元数据。两个 Valkey 同时覆盖生产 AOF 恢复路径。
- 在实际 Docker 恢复边界替换备份目录、移走运行目录，两者都拒绝，原内容与所有者保留，没有创建空回退目录。
- Authentik 文件实际备份/恢复及内容回读；重放安装后四份私有配置摘要保持。
- 已准备目录丢失和空目录替换、主私有环境文件对丢失、身份私有文件及身份数据一起丢失，均在重新初始化前拒绝；恢复测试原件后再次核对四份摘要。
- 命名空间丢失拒绝而停止功能仍可用；真实 systemd 前置以错误 UUID 拒绝后续标记执行。双文件系统来宾另实际卸载备份盘，确认备份拒绝且没有在系统盘上回退创建数据。
- 真正内核重启；同一系统盘由第二次独立 QEMU 启动。两次 boot ID 不同，重启后数据库/身份健康、PostgreSQL 行 `42` 和四份配置均保持；来宾源码、安装的 Root helper、只读介质、原始基础镜像均核对保持。

这些内存数是测试硬件，不是最低资源承诺或生产负载认证。当前模板仍包含 PostgreSQL 8 GiB shared buffers、MariaDB 8 GiB buffer pool 等工作站参数；完整通用资源配置与安装前容量预算继续实现。XFS 通过路径发现分支并不代表实际 XFS 安装验收；目前此组件真实矩阵仅 Ubuntu 26.04 amd64/ext4。

## 原始证据与失败保留

[机器可读证据](portable-storage-20261212-evidence.json)记录两次启动标识、每份串口日志 SHA256、介质 ISO SHA256、原基础镜像及冻结的 124 份源码摘要。私有原件保存在开发主机 QA 根 `/data/GitRepos/.whaledeck-vm-qa/install.OICvIppH/` 下对应来宾目录；`final-independent.json` 仅在独立核对所有阶段、摘要与进程终态后写入 pass。

本地普通调用者回归 23 个发现项中 21 个通过、2 个 Root 专项跳过；上述两台来宾分别实际执行全部 23 个。环境生成检查通过，68 份 Bash 语法和 Python AST 通过。未以普通用户跳过项替代 Root 验收。

保留原始失败来宾、介质和日志，不向后回填通过：

| 失败/中断 | 事实与处理 |
| --- | --- |
| `2ihau_dy` / `jnrx5n_l` | MariaDB 验收 SQL 的引号错误，随后恢复临时容器的 procfs 绑定被 runc 拒绝；分别修正 QA SQL 和产品绑定策略 |
| `5izewaij` / `u3r7_j4o` / `4fwrxssn` | QA 选中只读 seed 盘、QEMU 参数和启动设备次序错误；无产品首装通过证据 |
| `213157cw` | AOF 开启时恢复快照后健康，但真实值不是 `42`；修复产品 RDB→AOF 转换 |
| `smbba6iz` | 固定 Valkey 9 的 RDB base 被整份 AOF checker 当作 RESP；按实际 manifest 分别检查原生 RDB 和增量 |
| `i82j_k4a` / `zj4y29hi` | 六库恢复等已通过，重启探针创建数据库误走本地 peer 认证；改为显式 TCP 后重新干净验证，不给旧轮签重启通过 |
| `emxngd_n` / `yflfemw1` | 新增“生成私有环境后才能准备”保护正确拒绝旧 QA 次序；修正 QA 次序，产品安装器本来已先生成环境 |
| `hnw6whst` | 12 GiB 双盘来宾停在 Authentik worker unhealthy，缺少当时来宾日志，原因未证实；保留失败，不宣称已确定 OOM。64 GiB 新来宾完整通过，不把它写成原轮成功 |
| 本机剩余空间不足 | 70 GiB 启动门槛先拒绝新来宾；对已停止的旧 QA ISO 核对复制、摘要和所有者后保留原路径链接，腾出空间再启动；门槛不变 |

单文件系统来宾曾收到一次 ACPI 停止请求，但原始日志和独立最终结果证明它实际完成了全部链路与重启。保留请求及 `stop-request-reconciled-with-pass.json`，不把请求误写成实际失败。

## 尚待整合

WhaleDeck 总安装器、不可变发布/源码兼容声明、文件/应用历史和开发空间存储尚需统一接入本登记。在真实 `ProtectSystem=strict` 服务里，还须验证受控可写 bind mount 的来源与 FD 身份，不能直接放宽挂载检查。应用保护结论须按实际 bind/named-volume 源与目标拓扑判断，同盘只能称留存。

示例 SQL Server/Authentik 专属镜像站默认值待切换为官方固定摘要或明确实例镜像配置；已完成匿名上游 manifest 摘要初检，不能据此签整包在线安装。完整资源/CPU 指令矩阵、同版 WhaleDeck 在线和实际无 VNIC 离线六阶段、采购页面真实业务与持久化恢复、原实体工作站和最终 master 均继续。
