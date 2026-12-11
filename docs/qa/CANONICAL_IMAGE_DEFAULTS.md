# 官方镜像默认值与验证边界

2026-12-12。继存储组件 `94ca53ea48c8e5926af89d0e02eb48bf04ff2b7e` 的两种布局原生验收后，仅将 `.images.env.example` 的 SQL Server 和 Authentik 默认仓库改为官方地址；标签与不可变 SHA256 不变，其余五个镜像不变。现有 `.images.env` 不因示例更新而覆盖；需要镜像站的实例仍可明确配置其私有文件，凭据不得放进示例或 Git。

- SQL Server：`mcr.microsoft.com/mssql/server`。官方地址依据 [Microsoft 容器安装说明](https://learn.microsoft.com/en-us/sql/linux/install-upgrade/quickstart-install-docker)。
- Authentik：`ghcr.io/goauthentik/server`。官方地址依据 [Authentik 断网环境镜像清单](https://docs.goauthentik.io/install-config/air-gapped)。

[机器可读结果](canonical-image-defaults-20261212.json)来自对官方 Registry API 的匿名只读请求。逐字节验证原 manifest/index SHA256；Authentik 另选择唯一 linux/amd64 条目并核对其 manifest 摘要，两个本机缓存镜像的 descriptor 与平台信息均和该固定摘要相符。验证时没有拉取新镜像层、修改本机标签、启动容器或读取生产私有环境。

首次核对缓存身份时，QA 错把 Docker 29 原生镜像存储返回的 manifest/index `.Id` 当作 config digest，断言失败。随后读取明确的 `.Descriptor.digest` 和平台信息，按其实际语义重新核验；原断言失败不是上游镜像不一致，也不能反记通过。该检查独立于 `94ca53e` 之前的实际组件来宾，不能借用旧来宾宣布后续提交已做完整在线安装。

这消除了新实例默认依赖开发机专属镜像站的问题。官方 manifest 可访问不代表所有网络都可用，也不代表新主机已传输全部层或完成服务首装；整包在线/无 VNIC 离线、支持矩阵、资源预算和完整业务验收仍继续。
