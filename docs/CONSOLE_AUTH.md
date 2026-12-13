# 控制台认证与升级

## 先确认使用场景

- **单人、本机**：默认行为不变。API 只监听回环地址，未配置操作员时信任可访问该本机端口的进程。不要直接开放端口。原 [Nginx 示例](../deploy/nginx-console.conf) 适用于单管理员 HTTPS 入口。
- **多人、分学号**：使用下文的操作员文件和同源 HTTPS 站点。用户的控制台密码与上游学校账号密码相互独立。仅启用原 Nginx Basic Auth 并不会启用 Flask 的学号授权。

## 升级与配置

1. 更新前先把有本地修改的旧根配置安全备份到仓库之外，避免把个人内容带入示例。安装或更新依赖：`python -m pip install -r requirements.txt`。本版增加了 cryptography。
2. 版本库保存 `config.example.ini`。首次启动网页或使用默认主配置时，若没有 `config.ini` 会按示例独占创建，不覆盖已有文件。CLI 离线演练仅在缺失时直接读取示例。也可以自行复制模板、恢复备份。学号配置目录仍为 `students_cofig/<学号>/config.ini`。权限以目录名为准，Login.username 只用于上游登录。
3. 在网页配置页选择学号并保存。写入的登录密码使用 Fernet 加密；旧明文可读，在下一次配置保存时转换，生成的上一版备份也会保护登录密码。未保存过的旧文件、其他历史备份不会被批量修改。CLI 临时输入密码采用隐藏输入，不会自动写回。不要把已加密的值再次粘贴为新密码。
4. 默认自动创建 `web_data/private/login.key`。也可在**首次加密之前**通过本机密钥管理器向所有相关进程注入同一个 `YUN_CREDENTIAL_KEY`（Fernet 密钥），环境变量优先。不要提交密钥，单独备份，限制服务账号之外的文件读权限。迁移时要同时恢复原密钥。解密失败时不回退为明文；更换密钥前须安排重新录入。该机制不能抵御同时能读取配置和密钥的本机用户。
5. 令牌及设备配置保持兼容原 INI 格式；**选择保存的令牌、代理信息、旧备份仍是敏感数据**。限制 INI、备份及数据目录的权限。浏览器地图 SDK 使用的地图密钥须在提供商处设置站点限制。

## 登录和续期

- 手动登录未勾选保存时仅验证账号，不为下一次任务缓存令牌。真实运行未勾选时，新身份通过一次性标准输入管道交给本次子进程，不放入命令行、环境变量或网页响应。不会清空既有令牌。登录成功后仍可能更新学校地址和设备资料。
- 网页运行和定时任务各有独立保存选项。新任务默认不保存。旧计划未记录这一选项的，继续采用原先写回行为；请在计划编辑页检查并重新保存。
- 预检区分 HTTP 状态与业务状态。明确的 401 进入现有重新登录流程；其他拒绝或结果不明时不启动。登录重试仅限连接建立超时，不重试密码错误、读取超时或结果未知的请求。
- 登录返回只包含状态、保存结果、必要的节点显示名和受控错误信息，不含子进程诊断或内部结果。

## 可选：同源多操作员模式

在服务器上为每位操作者生成各自的密码哈希（通过提示输入，不要写进命令行）：

```sh
python -c "from getpass import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass()))"
```

把哈希填入仓库和静态目录之外的 JSON 文件，仅允许服务用户读取。下例的两个值需替换为上一步各自生成的完整哈希：

```json
{
  "manager": {"password_hash": "管理员的完整哈希", "admin": true},
  "operator": {"password_hash": "操作员的完整哈希", "students": ["A", "B"]}
}
```

启动时指定 `python web_app.py --operators /etc/yun-console/operators.json` 或设置 `YUN_OPERATORS_FILE`。修改后重启。显式指定缺失或不合法的文件将阻止启动，不会自动切换成单人模式。

- 管理员可管理全部资源。普通操作员可查看授权账号配置的脱敏视图、照片、历史、统计、运行和计划，维护自己的照片，登录、启动和停止授权账号的任务。任务表库为共享只读。账号管理、改配置、全局节点与地图设置、写任务表和变更计划仅管理员可用。
- 生产环境使用同源页面和 API，使用 HTTPS。若沿用 [部署片段](../deploy/nginx-console.conf)，保留站点 Basic Auth，确保入口和操作员文件中同一用户名使用同一密码。在 **已启用 Flask 操作员认证的独立站点** 中，将 API location 内清空 Authorization 的指令替换为以下两行。仅转发至本机 Flask，不能将此头发送至上游学校服务。不要在日志中记录该头。

```nginx
proxy_set_header Authorization $http_authorization;
proxy_set_header Host $http_host;
```

- 部署验证：未认证 API 应返回 401；普通账号列表仅出现授权学号，访问未授权学号或全局管理操作应返回 403；管理员可正常使用原管理功能。普通操作员模式不开放跨域调用，前端使用同源 API。

## 离线回归

安装 `requirements-dev.txt` 及 Node.js 后运行 `python -m pytest -q`。重点用例见 [认证回归](../tests/test_auth_boundaries.py) 和 [前端账号切换](../tests/test_web_account_isolation_ui.py)。
