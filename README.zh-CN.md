# Mattermost Local CLI

[English](README.md)

本地优先的 Mattermost CLI，命令习惯参考 `discord-cli` / `tg-cli`：**历史拉取 → SQLite 缓存 → 增量同步 → 离线搜索/导出**。

Python 3.10+。命令为 `mm` 和 `mattermost-cli`，**不覆盖** Mattermost Desktop 的 `mattermost.exe`。普通账号即可，不需要管理员令牌。

## 安装

```powershell
# 在源码根目录
uv tool install .
mm --version
mm --help

# 从新版源码更新本地安装
uv tool install --reinstall .
```

也可以 `pipx install .` 或 `pip install .`。如果已安装其他提供 `mm` 的工具，请在独立虚拟环境安装，不要强制覆盖。包名是 `mattermost-local-cli`，不同于 PyPI 上已有的 `mattermost-cli`。

## 登录

### Personal Access Token（推荐）

如果服务器启用了 PAT，在 Mattermost 的账号安全设置中创建。请用普通账号，并只加入需要访问的频道。PAT 继承账号权限，不是天然的只读 token。

```powershell
mm auth --url https://chat.example.com/mm --save
# 交互式隐藏输入 token，不要把 token 写入命令行参数/聊天窗口。
mm status --yaml
mm whoami --yaml
```

支持服务器子路径，如 `/mm`。只允许 HTTPS；HTTP 仅允许 loopback 开发服务器。不支持绕过 TLS 校验。

- Windows：使用当前 Windows 用户的 **DPAPI** 加密保存 token。
- macOS / Linux：使用系统 keyring；没有可用 keyring 时拒绝明文保存。
- 密码不会保存，token 不会出现在结构化结果和错误中。
- 不会自动读取浏览器或桌面客户端 Cookie。此版本不包含桌面会话导入。

### 用户名、密码和 MFA

```powershell
mm auth --url https://chat.example.com/mm --password --save
```

须在交互式终端运行，密码和 MFA 输入隐藏。SSO-only 服务器不支持此方式，请使用服务器允许的 PAT 或已有 session token。

### 自动化

从本机 secret manager 注入 `MATTERMOST_URL`、`MATTERMOST_TOKEN`，然后 `mm auth` / `mm status`。两者必须同时设置，防止旧 token 被发往另一个服务器。环境变量优先于已保存凭据。

也支持 `mm auth --url URL --token-stdin --save`，从标准输入读取 token；不要把 token 放进 shell 历史。`--save` 才持久化凭据，不加则仅验证。

## 常用命令

```powershell
mm teams --yaml
mm channels --yaml
mm channels --team demo --yaml
mm info demo/town-square --yaml

# 拉取最新消息，同时缓存；-n 是消息总数，不是页数
mm history demo/town-square -n 1000 --yaml
mm history CHANNEL_ID -n 100 --json
mm sync demo/town-square --yaml

# 默认只刷新已缓存且仍加入的频道，不含私聊
mm refresh --yaml
# 显式选择所有已加入的普通频道，首次每频道最多 500 条
mm refresh --all -n 500 --yaml
# 私聊/群聊必须明确选择；也可直接 history 某个私聊 ID
mm refresh --all --include-dms --yaml

# 以下读取本地缓存，不需要登录或联网
mm search "关键字" -c demo/town-square -n 20 --yaml
mm recent --hours 24 -n 20 --yaml
mm today -n 50 --yaml
mm stats --yaml
mm cache-info --yaml

# 在线查询，不写入缓存，也不标记已读
mm unread --yaml
mm unread --team demo --yaml
mm unread demo/town-square -n 20 --yaml
mm unread DM_CHANNEL_ID -n 20 --yaml
mm thread POST_ID -n 100 --yaml
mm remote-search "in:town-square keyword" --team demo -n 20 --yaml

# 导出频道的全部本地缓存，不覆盖现有文件
mm export demo/town-square -f json -o messages.json
mm export demo/town-square -f yaml -o messages.yaml
mm export demo/town-square -f csv -o messages.csv

# 发送必须明确 --yes；未提供时不发生网络请求
mm send demo/town-square "Hello" --yes
mm send demo/town-square "Reply" --reply-to ROOT_POST_ID --yes

# 只删除本地缓存，绝不删除服务器消息
mm purge demo/town-square --yes
```

别名：`login` = `auth`、`messages` = `history`、`chats` = `channels`、`sync-all` = `refresh`。

同名频道跨团队会报歧义，不进行可能错误的模糊选择；使用 `team/channel`、`--team` 或频道 ID。一对一私聊（`type: D`）和群聊（`type: G`）使用 `channels` 输出的频道 ID，不会为了查历史创建新私聊。

## 未读消息

- `mm unread` 仅列出有未读或未读提及的频道，不请求正文。范围与 `mm channels` 相同：已加入团队返回的频道和私聊/群聊，按频道 ID 去重。`--team` 限定团队频道，私聊/群聊不归属团队。私聊正文用频道 ID 查询。
- `mm unread CHANNEL -n 20` 读取单个频道的未读窗口，默认 20 条、最多 200 条。窗口从最早的未读位置开始，返回的这批按时间从新到旧排列。`count` 是实际返回条数；`limit_reached: true` 表示已到本次上限，不代表读完。
- `unread_messages`、`unread_mentions` 是服务器计数，可能受静音或「仅提及」设置影响。正文基于频道已读位置，不等同于折叠线程的单独未读状态，也不是仅提及列表；计数和正文条数不保证一致。缺少可靠的频道已读位置时，命令报错，不用最近历史冒充未读。
- 两种模式都不标记已读、不写本地消息缓存。其他客户端可能在查询期间改变未读状态，结果不是原子快照。

## 同步与缓存的准确边界

- 首次 `history` / `sync` 默认只拉最近 N 条；这**不是完整备份**。增量同步抓取自检查点之后修改的消息，包括旧帖编辑；按 post ID 幂等写入。
- `history` 不会跳过已有增量检查点，避免一次手动拉取漏掉未同步的修改。
- Mattermost `since` API 不支持分页，最多返回 1000 条。达到上限时退出非零且**不推进检查点**，请运行：

  ```powershell
  mm sync demo/town-square --full
  ```

- `--full` 分页拉取全部当前可见历史，然后事务性替换该频道缓存；可对账删除消息。频道很大时耗时和内存随历史规模增加，执行期间服务端持续变更不构成事务快照。
- 普通用户 API 不保证返回删除的消息。增量遇到 tombstone 会删除本地对应记录，否则需要定期 `--full`；不申请管理员权限来读取已删除内容。
- 退出频道/失去权限不会自动抹除已下载数据。`refresh` 会报告已不再加入的缓存频道，可用 `purge ID --yes` 清理。
- 缓存按**服务器 URL + 用户 ID**分库。离线命令使用最后一次 `auth` / 拉取选中的缓存，`cache-info` 显示具体账号和路径；`status` / `whoami` 只验身份，不切换离线缓存。
- 默认数据目录由 `platformdirs` 选择（Windows 通常在 `%LOCALAPPDATA%\mattermost-cli`）；可用 `MM_HOME` 覆盖。聊天数据库、导出文件包含敏感明文，不能提交到 Git 或放在公共共享目录。Unix 文件权限为 0600；Windows 继承用户目录 ACL，DPAPI 只保护 token，不加密聊天数据库。
- 本地搜索为字面子串搜索；支持中文，不解释 `%` / `_` 通配符；SQLite 默认仅对 ASCII 不区分大小写。`today` 从本地时区午夜计算。
- 尚不提供附件下载、实时 WebSocket 监听、自动调度或完整备份保证。

## 结构化输出

非 TTY 默认 YAML；每个业务命令支持 `--yaml` / `--json`。也可设置 `OUTPUT=yaml|json|human|auto`。human 模式当前同样显示可读 YAML。

```yaml
ok: true
schema_version: '1'
data: []
```

失败退出码为 1：

```yaml
ok: false
schema_version: '1'
error:
  code: not_authenticated
  message: Run mm auth --url URL --save first.
```

`refresh` 部分失败也返回 1，`error.details` 保留成功与失败频道列表。Click 参数语法错误退出码为 2，输出普通用法提示。消息字段保留 Mattermost API 的 `id/channel_id/user_id/message/create_at/update_at/root_id/file_ids` 等；时间戳是 Unix 毫秒。本地查询额外提供 `channel` 引用。

## 安全设计

- token 不作为 CLI 参数；异常不输出响应正文或认证头。
- 拒绝 HTTP 远程站点、含用户名/密码的 URL 和重定向；默认校验 TLS。
- GET 请求遇到 429 / 502 / 503 / 504 最多重试 3 次，单次等待最多 30 秒，网络超时 30 秒。
- 写请求从不自动重试，避免超时导致重复发帖。查询不标记已读、不加入频道、不建私聊。
- 导出使用独占创建，不覆盖目标文件；CSV 对危险公式前缀加单引号。
- 源码与测试不包含真实 Mattermost 服务器地址、账号资料、凭据或聊天记录。自动化测试只用合成数据。

## 开发与验证

```powershell
uv sync --group dev
uv run pytest -q
uv run ruff check .
uv build

# 必须先安装 mm；通过真实子进程 + loopback HTTP socket 验证
python scripts/smoke.py --executable mm
```

单元/回归测试涵盖分页、编辑/删除、1000 条溢出保护、子路径、未读查询、离线搜索、账号隔离、重试、发送确认、DPAPI 合成凭据往返及 CSV 安全。`scripts/smoke.py` 运行已安装的 CLI，在临时目录对合成 HTTP 服务器执行完整流程，不连接真实 Mattermost，不读取真实凭据。

CI 运行 Linux / Windows 和 Python 3.10 / 3.13 矩阵。**自动化通过不等于真实账号已经登录或在每种服务器版本上验证过。** 首次使用请执行 `auth`、`status`、`channels`、`unread` 做只读验收。

## 已有项目与实现选择

- [官方 mmctl](https://github.com/mattermost/mattermost/tree/master/server/cmd/mmctl)：远程管理 CLI，适合管理员操作。
- [rhnvrm/mattermost-cli](https://github.com/rhnvrm/mattermost-cli)：现成的在线消息查阅工具。调研版本 v0.0.4 默认 JSON，但没有本地 SQLite 同步和 YAML；服务器子路径与 Windows 凭据保存也需要额外处理。
- 本项目是基于 [官方 REST v4 API](https://docs.mattermost.com/api) 的独立实现，未复制上述项目源码。同步边界参考 [官方 posts API 定义](https://github.com/mattermost/mattermost/blob/master/api/v4/source/posts.yaml)。

[MIT License](LICENSE).
