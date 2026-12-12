# 云运动自动跑步脚本（Yun2Face Console）

云运动（校园跑步）任务的**本地网页控制台 + 命令行工具**：人脸素材预检、跑步任务表管理、离线演练 / 真实运行、按学号定时任务、学期统计与历史导入、路线预览与轨迹合成。

> 本仓库由 [Zirconium233/yunForNewVersion](https://github.com/Zirconium233/yunForNewVersion) 修改而来：协议实现与规则沿用上游，本地面板 / 定时任务 / 任务表工具为本仓库新增；配置与任务表已按**安徽邮电职业技术学院**整理，更适合安邮宝宝体质。

控制台默认在本机运行。浏览器访问 `127.0.0.1:8000` 的前端，前端向 `127.0.0.1:8765` 的 Flask API 请求数据。也可以直接使用命令行工具。

> ⚠️ 仅用于学习与自查接口行为，请遵守所在学校的规定。任何字段对齐都不构成"绕过"承诺——服务端还有行为/数据层面的分析（配速分布、请求节奏、TLS/HTTP 指纹等），也不保证任何账号能通过校验。

---

## 功能一览

网页控制台由 `web/` 中的原生 HTML/JS 前端和 `web_app.py` 中的 Flask API 组成。前端无需构建，支持手机、平板和桌面布局，也支持浅色和深色主题，共 10 个页签：

| 页签 | 功能 |
|---|---|
| 人脸素材 | 按学号上传照片、YuNet 自动检测生成标注、手工拖动人脸框 / 五点微调、批量预检、删除；标注与照片内容哈希（`source_sha256`）绑定 |
| 跑步任务 | 浏览任务表（速度 / 里程 / 步数曲线）、单表校验、全部校验、导入、复制 / 改名 / 删除、按配速缩放或漂移**派生**新表、送入项目目录 |
| 运行控制 | 选择学号账号、任务目录、任务表、人脸源与标注，启动**离线演练**或**真实运行**并实时看日志 / 退出码；预览实际命令行 |
| 定时运行 | 按每周运行日与时间范围自动跑（男/女组内随机抽表、支持全选/工作日/周末快捷配置）；学号取左侧学号栏选中项，列表只显示该学号的定时任务；启用/停用/立即运行/修改/删除 |
| 学期统计 | 读取服务端本学期记录（总次数、有效总次数、合格/不合格、早晨/晚上总次数与有效次数） |
| 历史导入 | 拉取服务端历史跑步记录 → 轨迹预览 → 另存为任务表（自动取下一个 `tasklist_N.json` 写入任务表库） |
| 路线预览 | 打表回放与 Deform 轨迹合成，离线画布对照参考路线与当前路线，输出指标与实际命令行 |
| 节点管理 | 管理多出口代理节点池（支持本机直连与 HTTP/HTTPS/SOCKS5 节点）、一键并发检测出口 IP / 延迟 / WAF 405 状态、按账号独立分配出口节点、一键负载均衡与批量迁移、支持 HTTP 405 自动故障切换 |
| 地图配置 | 高德地图、百度地图、腾讯地图、OpenStreetMap 四大提供商平滑切换；支持标准矢量、卫星影像、混合注记、暗色极客、地形等多源底图图层选择与持久化配置，提供实时连通性测试与离线 Canvas 自动回退保护 |
| 项目配置 | 编辑当前学号 `config.ini`；敏感字段留空保留原值，支持续期后写回 token |

命令行侧：

- `main.py`：登录 / 建记录 / 分批上传轨迹点 / 人脸窗口 / 结束链；支持离线演练与几何生成。
- `face_check.py`：人脸输入"上传前预检"独立工具（规则与运行链路完全一致）。
- `history.py`：拉取历史记录并保存成任务表。
- `live_probe.py`：只做登录 + 准入查询的 L1 探测，不创建跑步记录。
- `yun_route.py` / `tools/generate_route.py`：轨迹合成与几何模板生成。

---

## 环境要求

- **Python 3.9+**（开发验证于 3.11，线上部署验证于 3.12）
- Windows / Linux 均可；Windows 下用 `.venv` 或系统 Python 都可以，Linux 建议 venv + systemd
- 依赖见 `requirements.txt`。网页后端使用 Flask、Werkzeug 和 Waitress，其他依赖包括 `requests`、`gmssl==3.2.2`（**不要替换版本**）、`tqdm`、`schedule`、`mitmproxy`（仅抓包脚本用）、`pycryptodome`、`pillow`、`numpy`、`opencv-python-headless`
- `opencv`/`numpy` 用于网页端 **YuNet 自动检测** 与视频抽帧；不装也能跑基础预检，只是不能自动生成标注

## 安装

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux / macOS
source .venv/bin/activate

pip install -r requirements.txt
# 测试依赖（只跑测试才需要）
pip install -r requirements-dev.txt
```

> `gmssl` 必须锁 `3.2.2`：3.2.1 缺少 `mode/asn1` 参数，加密布局不同。

---

## 快速开始（网页控制台）

安装依赖后，在项目根目录开两个终端，分别启动 API 和前端。

```bash
# 终端 1：Flask JSON API 与定时调度器
python web_app.py

# 终端 2：独立静态前端
python -m http.server 8000 --bind 127.0.0.1 --directory web
```

浏览器打开 [控制台](http://127.0.0.1:8000)。访问 [配置接口](http://127.0.0.1:8765/api/config) 可检查后端。页签可用 `?tab=task` 等链接直接打开，浏览器前进和后退会恢复对应页签。

在手机或窄屏平板上，点页面顶部的「选择学号」展开账号列表。页签和较宽的表格可左右滑动。

自定义端口或分开部署时，在 [`web/api-config.js`](web/api-config.js) 中将 `window.YUN_API_BASE_URL` 设为 API 的完整来源（例如 `http://127.0.0.1:9000`）。跨源访问时，启动后端需加 `--frontend-origin http://127.0.0.1:8000`，可重复指定多个前端来源。线上可由同一个站点托管静态文件并代理 `/api/`，将 API 地址设为空字符串。部署示例见 [systemd 与 Nginx](deploy/README.md)。

现有 `/api/…` 数据接口保留原路径。原图、缩略图和参考线预览统一通过 `GET /api/media/{file|thumb|preview}/{学号}/{文件名}` 获取，响应包含 `mime_type` 和 Base64 编码的 `data`。

API 首次启动会在项目根目录创建或使用以下目录：

```
students_cofig/<学号>/config.ini     # 每个学号的账号配置
sutdents_face/<学号>/<照片>          # 人脸照片（目录名沿用历史拼写）
students_face_json/<学号>/<人脸图片标注json>.json  # 人脸标注
web_data/runs/                       # 运行日志：<年-月>/<年-月-日>.json，以及 schedules.json
out/                                 # 任务表锁定副本与缩略图缓存
```

推荐流程：

1. **左侧学号栏**点「+ 新建」建学号（或选中已有学号）；
2. 「人脸素材」上传正面自拍 → 「批量生成标注」（自动检测）→ 手工核对框/五点 → 「批量预检」；
3. 「跑步任务」导入或选择任务表 → 校验（里程/配速/步频/点数/围栏）；
4. 「运行控制」：先用 **离线演练** 确认命令行与轨迹，再切 **真实运行**（需要配置里的 token 或登录）；
5. 「定时运行」：选中左侧学号 → 选任务表/时间（需要人脸的任务要先准备人脸源）→ 保存；
6. 需要历史数据时用「学期统计」「历史导入」。

> 真实运行会**创建服务端记录**。第一次请先用离线演练把配置和任务表走通。

---

## 配置

每个学号一份 `config.ini`（网页「项目配置」页可直接编辑，也可手工改 `students_cofig/<学号>/config.ini`）：

### `[Yun]` 主机与协议参数

| 键 | 说明 |
|---|---|
| `yun_host` | 云运动主接口地址 |
| `school_host` | 学校跑步接口地址（形如 `https://sports.example.com:8000`；带 `/m-api/` 或私网 IP 时要保留完整 URL） |
| `school_id` / `school_name` / `school_login_url` | 学校目录参数（`school_login_url` 需与学校对应，如 `appLogin` / `appLoginHGD`） |
| `app_edition` | 请求头 `version`，按当前 App 版本填（本仓库 `config.ini` 为 `3.6.7`；协议分析基线 3.6.6） |
| `PublicKey` / `PrivateKey` | SM2 密钥对；生产加密只需要公钥，仓库示例私钥不配对属正常 |
| `cipherkey` / `cipherkeyencrypted` | 登录/学校目录旧路线的固定 SM4 key 与其 SM2 密文 |
| `md5key` | 签名用 appsecret |
| `platform` | 固定 `android` |

仓库自带的 `config.ini` 已指向 **安徽邮电职业技术学院（schoolId=195，`sports.aiyyd.com:8000`）**，换学校请改这里。

### `[User]` 身份

`token`（留空时网页「登录」或 `main.py` 会尝试用 `[Login]` 账密登录）、`device_id`、`device_name`（格式 `厂商(型号)`）、`sys_edition` / `sys_version`、`legacy_uuid`（旧协议兼容，默认关闭，每请求随机大写 UUID）。

### `[Run]` 跑步参数

`split_count`（每组轨迹点数，默认 10）、`strides`（步幅/米）、`min_distance`、`allow_overflow_distance`、`single_mileage_min_offset` / `single_mileage_max_offset`、`cadence_min_offset` / `cadence_max_offset`、`min_consume` / `max_consume`、`exclude_points` 等，均有示例值可改。

### `[Login]`

`username` / `password`，供登录与 **401 自动续期** 使用（`--reauth-save-token` 或网页勾选后会写回新 token）。

### 学校地址查询

```bash
python tools/getUrl_Id.py --list
python tools/getUrl_Id.py --school "学校全称" --write --config config.ini
```

已抓好的对照表见 [`docs/SCHOOL_DIRECTORY_20260913.md`](docs/SCHOOL_DIRECTORY_20260913.md)。连接失败先核对学校地址，不要猜端口。

---

## 命令行

```bash
# 交互式（选配置 → 可选登录 → 选任务表 → 执行）
python main.py

# 全自动打表（指定配置与任务表目录）
python main.py -a -f students_cofig/<学号>/config.ini -t tasks_fch

# 加轨迹漂移
python main.py -a -f config.ini -t tasks_fch -d

# 离线演练（零网络、不写配置、不 sleep）
python main.py --dry-run --dry-home dry_run_home.json

# 几何模板生成（V4，替代打表；不能与 -t/-d 混用）
python main.py --route-config examples/routes/deform_fch.json -f config.ini

# 人脸任务：照片 + 标注 JSON；或视频（逐帧标注，需 opencv）
python main.py -a -f config.ini -t tasks_fch \
  --face-photo sutdents_face/<学号>/<人脸图片> \
  --face-detection students_face_json/<学号>/<人脸图片标注json>

# 登录重试 / 会话续期
python main.py -a -f config.ini -t tasks_fch --login-retries 2 --login-retry-delay 3 --reauth-save-token
# 关闭 401 自动重登：--no-auto-reauth
```

路径契约：显式传入的相对路径按**调用时工作目录**解析；未传入的缺省资源按项目根解析。

仓库不附带默认任务表。请先将自己的 JSON 任务表放入本地 `tasks_fch/`（或用 `-t` 指定其他目录），再在控制台按需手动分组。示例路线配置中的 `source_json` 也需要指向自己的本地数据。文件名以 `tasklist` 开头的文件不会纳入版本控制。

### 其他工具

```bash
python face_check.py rules                  # 打印全部阈值
python face_check.py check 图.jpg [标注.json]  # 单张预检（无标注则自动检测）
python face_check.py gen 文件夹 --out out      # 批量预检并产出标注
python face_check.py video 视频.mp4 [标注.json] # 视频源预检
python face_check.py show 图.jpg [标注.json]    # 画框+五点+门限线

python history.py                           # 交互式拉取历史跑步记录
python live_probe.py <raRunArea>            # 准入探测（0=Y 2=缺主机 3=登录失败 4=业务失败 5=非Y/未知）
```

---

## 定时运行

- 定时计划保存在 `web_data/runs/schedules.json`，每天固定 `HH:MM` 执行；
- 学号取**左侧学号栏**选中项：列表只显示该学号的定时任务，切换学号即切换；
- 时间固定按 **北京时间（UTC+8）** 解释，不跟随服务器时区；需要别的时区用环境变量 `YUN_SCHEDULE_TZ_OFFSET_MIN`（分钟，东八区=480）覆盖；
- 错过的运行**不补跑**：晚于计划时间超过 15 分钟直接顺延到下一次（日志会显示"已跳过 N 次"）；
- 启动失败时，只有仍在原计划 15 分钟宽限和允许时段内才会在 5 分钟后重试；不会用重试时间重新计算宽限。
- 选了具体任务表时，调度器会把它复制到 `out/task_pick/<run_id>/` 并以单表目录作为 `-t`，避免脚本随机换表；
- 运行日志首次写入时按定时时区（默认北京时间）的开始日期归档到 `web_data/runs/<年-月>/<年-月-日>.json`。没有开始时间的归入 `web_data/runs/unknown/unknown.json`。修改定时时区后，已有日志仍使用原归档文件，网页「运行控制」会按当前定时时区显示。服务启动时自动拆分旧的 `runs.json`，全部写入后才删除原文件，迁移失败时保留原文件并中止启动；
- 多学号并发建议**错开时间、控制在 2–3 个以内**：同一出口 IP 同时高频发请求时，学校侧可能重置 TLS 连接，而脚本对"结果未知"的写请求不会自动重放（见常见问题）。

## 人脸核验

任务 `runFaceStatus=Y` 时脚本会按服务端下发的 `randomList` 打开人脸窗口：

- 网页端流程：上传照片 → 自动检测生成标注（含 `source_sha256` 绑定与 `bind_apply` 坐标系声明）→ 批量预检（取景质量门 + APK 压缩链）→ 运行时自动带上 `--face-photo` / `--face-detection`；
- 照片按 EXIF 摆正、宽度 > 720 才缩放、超过 150KB 走质量阶梯（80→20），与 App 行为一致；
- 窗口按单调时钟计时，`faceTime + 4s` 为总预算；比对失败立即重试 ≤3 次，等待期复发同一张图；
- 窗口未弹或比对未确认 → **拒绝发送 finish**，脚本停止并保留现场（不静默收尾、不自动补发）。
- 不支持人脸注册/预登记链路；**断点续跑（窗口持久化）未实现**，进程中断后不会恢复未完成窗口。
- 细节与策略偏差见 [`docs/USAGE.md`](docs/USAGE.md) §4。

## 路线预览 / 轨迹合成

网页「路线预览」支持两种方案：

- **打表回放**：直接使用任务表原始轨迹；
- **Deform 轨迹合成**：以底图 JSON 为参考，生成新的轨迹点（可设随机种子、采样间隔），输出可校验的任务表。

命令行等价入口是 `--route-config <json>`（示例见 `examples/routes/`），生成逻辑与网页共用 `yun_route.py`。原理见 [`docs/ROUTE_GENERATION.md`](docs/ROUTE_GENERATION.md)。

---

## 目录结构

```
Yun2Face-Console/
├─ web_app.py              # Flask JSON API、运行管理与定时调度
├─ account_context.py       # 账号级配置 / API 客户端 / HTTP Session 隔离边界
├─ web/                    # 独立静态前端（index.html / app.js / api-config.js）
├─ web_shared.py           # Web 共享服务层（路线合成预览、校区与底图检索、配置脱敏）
├─ main.py                 # 命令行主流程
├─ yun_http.py             # 请求构造 / SM2/SM4 / 响应解码 / 续期钩子
├─ yun_session.py          # token 401 自动重登（只重发一次）与会话统计
├─ yun_face.py             # 人脸窗口状态机、图像链、比对重试
├─ core/                   # 离线预检规则（规则原文副本）与最小导入替身
├─ face_check.py           # 上传前预检独立工具（rules/check/gen/video/show）
├─ task_tools.py           # 任务表校验、派生、里程重算
├─ task_storage.py         # 任务文件暂存、原子替换与历史导入排重
├─ video_preflight.py      # 视频源逐帧预检
├─ yun_route.py            # 轨迹合成 / 几何模板生成
├─ history.py              # 拉取历史跑步记录
├─ live_probe.py           # 准入探测
├─ tools/                  # 学校目录、登录、漂移、配速、抓包等辅助脚本
├─ models/yunet.onnx       # 网页端人脸自动检测模型
├─ deploy/                 # Ubuntu systemd 服务与安装脚本
├─ docs/                   # USAGE / ARCHITECTURE / ROUTE_GENERATION / 学校目录
├─ tests/                  # 离线 pytest 测试
├─ examples/routes/        # 路线生成示例配置
├─ config.ini              # 示例配置（安徽邮电职业技术学院，schoolId=195）
├─ students_cofig/         # 运行时生成：每学号 config.ini（含 token，不入库）
├─ sutdents_face/          # 运行时生成：人脸照片（不入库）
├─ students_face_json/     # 运行时生成：人脸标注（不入库）
├─ web_data/               # 运行时生成：运行日志 / 定时计划（不入库）
└─ out/                    # 运行时生成：任务表锁定副本 / 缓存（不入库）
```

## 数据与隐私

以下目录属于**个人数据/运行产物，已加入 `.gitignore`，不要提交到公开仓库**：

| 目录 | 内容 |
|---|---|
| `students_cofig/` | 每个学号的 `config.ini`（含 token、可能含账密） |
| `sutdents_face/`、`students_face_json/` | 人脸照片与人脸标注（生物特征数据） |
| `tasks_fch/tasklist*` | 本机任务表。自定义文件名不一定被忽略，提交前用 `git status` 核对 |
| `web_data/` | 任务分组映射、跑步记录、定时计划、运行日志 |
| `out/` | 任务表副本、缩略图缓存 |

备份或迁移任务库时，请同时保存任务目录和 `web_data/task_groups.json`。同名导入需确认覆盖；新文件没有分组字段时沿用原分组，明确指定组别时采用新值。若提示分组映射损坏，请先备份并修复或还原映射，再重试保存。

控制台默认只监听 `127.0.0.1`。**不要在公网直接暴露端口**；需要远程使用时请通过 SSH 隧道或放在带鉴权的反向代理后面。

## 测试

```bash
pip install -r requirements-dev.txt
pytest -q
```

测试全部是**离线**用例（假传输 / fixture），不需要账号、不访问网络。命名中的"离线兼容"只证明本地实现与反编译证据一致，不代表服务端接受或能通过人脸。

## 部署（Ubuntu 22.04 + systemd）

```bash
cd /opt/yunForNewVersion
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
sudo bash deploy/install_systemd.sh /opt/yunForNewVersion
```

```bash
sudo systemctl status yunfornewversion-web.service
sudo journalctl -u yunfornewversion-web.service -f
```

systemd 服务在 `127.0.0.1:8765` 运行 Flask API 和定时调度器。Nginx 从 `web/` 提供静态页面，并将 `/api/` 请求转发给后端。运行日志写入 `web_data/runs`。配置示例见 [部署文档](deploy/README.md)。

## 常见问题

**1. `传输失败(结果未知，勿自动重发)` / `Max retries exceeded … SSLEOFError` / `RemoteDisconnected`**

写请求在传输层被对端中断或超时。服务端可能已经入账，脚本按设计**不会自动重放**，只会停止并报告 `recordId` 与最后确认位置。先用 `python history.py` 或官方 App 查记录状态，再决定下一步，不要盲目重发。

**2. token 过期 / `code=401`**

默认开启"401 → 自动重登 → 重发一次"（仅安全边界内），网页运行时勾选"续期后把新 token 写回配置"即可持久化。用 `--no-auto-reauth` 可关闭。

**3. 人脸窗口未通过 / 漏窗**

窗口比对未确认、或实际经过范围内存在未完成窗口时，脚本拒绝发送 finish 并停止。请在官方 App 完成核验或重新安排一次任务；不支持自动补拍。

**4. `isStandard` 非 Y 或 `isCheat=Y`**

服务端明确判定不达标/作弊，脚本停止，不再发尾批与 finish。按提示检查配速、步频、里程与踩点后再决定。

**5. 服务端留下"未完成"记录**

被策略停止时服务端可能已创建记录，但不会 finish。可在官方 App 的跑步记录里删除该条。

**6. 定时任务没跑**

- 检查服务器/浏览器时区提示：定时按北京时间解释，`YUN_SCHEDULE_TZ_OFFSET_MIN` 可覆盖；
- 晚于计划时间超过 15 分钟会被跳过（页面会显示"已跳过 N 次过期运行"）；
- 任务处于"停用"状态，或左侧选中的学号与该任务不一致（列表只显示当前学号的任务）。

**7. 高峰时段多个学号同时跑容易失败**

学校服务器在 07:00–07:30 等高峰对并发连接更敏感，可能出现连接重置/读超时；建议错峰（间隔 5 分钟以上）并控制在 2–3 个并发，失败后按"结果未知"处理。

## 更多文档

- [`docs/USAGE.md`](docs/USAGE.md)：配置、人脸、失败分支、异常处置的详细说明
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)：模块边界与协议取证基线
- [`docs/ROUTE_GENERATION.md`](docs/ROUTE_GENERATION.md)：轨迹合成算法
- [`docs/SCHOOL_DIRECTORY_20260913.md`](docs/SCHOOL_DIRECTORY_20260913.md)：学校地址对照表
- [`deploy/README.md`](deploy/README.md)：systemd 部署
- [`proxy.md`](proxy.md)：手机抓包辅助流程（仅用于取证/兜底获取 token）

## 更新日志

- **2026-12-12 · 任务表保存、分组与导入修复**
  - **覆盖保护**：写入前校验文件编码、JSON 结构、轨迹点和摘要，先写入同目录临时文件，再替换目标文件。
  - **分组一致性**：兼容旧版顶层 `group`，改组时统一写入 `data.group`，取消时清除两处字段。复制、改名或删除失败时回滚关联映射。
  - **并发历史导入**：网页和命令行共用保存逻辑，文件名冲突时重新分配编号，不覆盖其他请求的记录。
  - **批量上传**：单个文件读取或覆盖失败不再中断整批，完成后显示成功、失败和跳过数量。
  - **离线回归**：新增 [任务持久化测试](tests/test_task_persistence.py)，运行 `python -m pytest -q tests/test_task_persistence.py`；前端行为用例需要 Node.js。

- **2026-12-10 · 七项审查修复**
  - **远程访问鉴权**：后端只允许监听回环地址；[Nginx 部署示例](deploy/README.md#通过-https-远程访问)通过 HTTPS 提供页面和 API，并要求 Basic Auth。
  - **配置页账号隔离**：切换学号时清空旧表单并暂时禁用保存；忽略过期响应，防止把上一个账号的配置写入当前账号。
  - **新建学号使用空白模板**：不再从主配置复制账号、令牌或密钥。
  - **定时任务重试**：启动失败后只在原计划的 15 分钟宽限期和允许时段内重试，不以重试时间重新计算宽限。
  - **任务表由用户自行添加**：仓库不再附带默认任务表；请在本地添加 JSON 文件并按需手动分组。`tasklist*` 已加入 Git 忽略规则，回归测试改用临时合成数据。
  - **定时任务编辑**：通过校验并成功落盘后才更新内存状态，校验或保存失败不会让修改部分生效。
  - **统计页账号隔离**：切换学号或重复刷新时忽略迟到的响应，避免显示其他账号或上一次请求的统计。
  - **全量离线测试**：在不含 `tasklist*` 文件的提交快照上验证，**326 项通过、0 项失败、7 项跳过**。

- **2026-12-02**
  - **「学期统计」新增早晨跑步与晚上跑步有效次数统计**：
    - `summarize_semester_runs` 与 `/api/statistics` 新增 `morning_effective`（早晨有效次数）、`evening_effective`（晚上有效次数）与 `effective`（有效总次数）；
    - 当服务端记录包含 `effectiveNum` 字段时严格按 `effectiveNum > 0` 口径统计（与 App 首页官方有效次数保持一致，排除同日超次等“合格但不计有效”的记录），不含该字段时平滑回退按 `isQualified` 统计；
    - 前端「学期统计」升级为 4 列 8 卡响应式布局，直观对比早晚总次数与有效次数，并补充测试覆盖。

- **2026-12-01**
  - **修复登录链路绕过节点代理导致本机 IP 被封时无法登录的问题**：
    - `tools/getUrl_Id.py` 的学校目录查询（`/api/app/lisshtcool`）改为经 `yun_http._new_session(proxy)` 发起请求，支持账号 `[Yun] proxy` 与运行期 `YUN_PROXY_OVERRIDE` 覆写，杜绝登录前置步骤泄漏本机 IP；
    - `tools/Login.py` 将账号出口代理完整透传至学校目录查询与登录客户端；当目录接口偶发异常且 `config.ini` 已有有效学校地址时自动沿用既有配置继续登录；
    - `web_app.py` 的 `do_login` 完善错误信息提取、返回实际出口节点并支持 HTTP 405 自动故障切换至健康节点完成登录，前端「运行控制」同步展示登录所用出口节点。

- **2026-11-30**
  - **多出口节点模式与账号级分流管理（`node_manager.py` /「节点管理」页签）**：
    - **账号级独立出口代理**：在 `yun_http.py` 与 `AccountContext` 中新增 `[Yun] proxy` 支持（`direct` 强制本机直连、代理地址如 `http://127.0.0.1:8888` / `socks5://...` 走指定节点），网页端、定时调度器与命令行 `main.py` 全部统一生效，无需重启服务；
    - **节点池与健康 / WAF 405 探测**：新增「节点管理」控制台页签与 `/api/nodes` 接口，支持增删改启停代理节点，并发探测各节点出口公网 IP、归属地、延迟与目标接口状态（正常 `HTTP 200` / 防火墙阻断 `HTTP 405` / 不可达）；
    - **按账号指定与一键均衡 / 迁移**：支持逐账号下拉指定运行节点，提供按定时任务权重「一键均衡分配（全部启用 / 仅健康节点）」及「批量故障迁移」工具；
    - **HTTP 405 自动故障切换（可选开关）**：开启后，当主节点在启动准入、登录续期、学期统计或历史记录查询阶段触发 HTTP 405 时，本次请求临时自动切换至其他已启用的健康备用节点执行（通过 `YUN_PROXY_OVERRIDE` 隔离，不篡改账号原分配配置），并在运行实例监控中清晰标注故障切换来源；
    - **隐私与凭据脱敏**：节点池配置保存于 `.gitignore` 忽略的 `web_data/nodes.json`，仓库内不存任何真实 IP 或服务器配置；含账号密码的代理 URL 在配置接口、前端展示与日志输出中自动脱敏；
    - **测试套件覆盖**：新增 `tests/test_nodes.py`，覆盖代理校验脱敏、节点池增删改同步、负载均衡与迁移、WAF 状态探测、HTTP 405 自动故障切换及 Flask 接口联动。

- **2026-11-23**
  - **控制台适配手机、平板和电脑**
    - 窄屏可折叠学号列表，照片操作集中在卡片内。页签和宽表格可在各自区域横向滑动。
    - 表单与弹窗按可用宽度和高度调整。人脸标注支持连续触控拖动，并在旋转屏幕后重新对齐图片。
  - **网页前端与 Flask JSON API 独立运行**
    - `web/` 可由静态服务器单独托管。九个页签支持直接链接和浏览器前进、后退。
    - Flask 保留业务接口，并通过 `/api/media/` 以 JSON 返回原图、缩略图和参考线预览。
    - 本地启动分为前端和后端两个进程。线上可用 Nginx 托管页面并代理 API。
  - **运行实例日志按月分目录、按天分文件**
    - 每条日志按定时时区的开始日期归档到 `web_data/runs/<年-月>/<年-月-日>.json`。缺少开始时间的记录归入 `unknown/unknown.json`。
    - 启动时自动拆分旧的 `runs.json`，全部写入成功后才移除原文件。迁移失败会保留原文件并中止启动。
    - 首次写入后固定归档路径。清理历史失败时，页面会报告错误并保留对应记录。
  - **运行实例监控按日期分组并可折叠**：
    - 「运行控制」页按定时时区的开始日期分组，最近的日期在最上方。同一天内开始时间较新的排在前面；
    - 日期标题、开始与结束时间使用同一定时时区。今天、昨天会标出相对日期和星期，没有开始时间的实例归入「未知日期」并放在最下方；
    - 每个日期标题可点击折叠或展开，条数保留在标题右侧。刷新列表、查看某条日志时保持已折叠的日期，整页重新加载后恢复为全部展开。

- **2026-11-18**
  - **基于一阶高斯-马尔可夫模型（FOGM）重构 `-d / --drift` 轨迹漂移算法**：
    - **废除老旧方法**：彻底淘汰原 `tools/drift.py` 中 `±1e-9` 经纬度（仅相当于 0.11 毫米物理偏移、近乎无效且全表刚体平移）的老旧实现；
    - **物理级平滑连续漂移**：引入卫星导航公认的**一阶高斯-马尔可夫过程（First-Order Gauss-Markov, FOGM）**，基于时间自相关（$\tau \approx 45\text{s}$，漂移标准差 $\sigma \approx 2.5\text{m}$）模拟真实卫星几何与电离层延迟导致的低频平缓随机游走；
    - **高频步态抖动**：叠加 $\sigma \approx 0.4\text{m}$ 的高频微抖动（Jitter），真实模拟跑步手臂摆动与手机姿态变化；
    - **硬限幅安全走廊**：设置 $5.0\text{m}$ 最大偏离硬上限约束，保证漂移绝不脱离操场跑道或校园道路范围；
    - **全表指标严格自洽**：漂移后根据新坐标实时累积重算点列 `runMileage` 与表头 `recordMileage`，消灭“表头总里程与点列累计不一致”的风控漏洞；
    - **100% 接口兼容**：保持命令行 `-d / --drift` 参数、控制台“轨迹微漂移”复选框与历史函数签名完全兼容，实现零感知升级；
    - **测试套件覆盖**：新增 `tests/test_drift.py`，全量覆盖漂移幅度、FOGM 连续相关性、限幅保护、随机种子复现与里程自洽性。

- **2026-11-17**
  - **修复时间范围定时任务晚间重复触发问题**：
    - **根本原因**：之前定时任务在时间范围窗口内触发启动后，`_schedule_step` 重新计算 `next_run` 时未指示跨日顺延，算法判定“当前时间仍在晚间设定的时间窗口内”，于是在剩余窗口内（例如 20:15 到 22:00 之间）再次随机抽取了下一个运行时刻，导致在同一个晚上反复触发多次；
    - **修复措施**：
      1. 任务触发启动或过期顺延后，向调度计算引擎传递 `advance=True`，将 `next_run` 严格顺延至下一个符合星期条件的有效运行日（跨日/跨周末），确保一天只跑一次；
      2. 调度步进中增加并发保护：若该任务上一轮进程仍在运行中，自动跳过，杜绝多实例并发重复启动。
  - **男组与女组跑步任务表随机化指标刚性约束**：
    - **男组指标保障**：使用男组任务表运行时，确保随机化之后的平均步频严格在 60 步/min 至 280 步/min 之间、配速严格在 3 min/km 至 13 min/km 之间、单次运行距离严格 &gt; 1.6km；
    - **女组指标保障**：使用女组任务表运行时，确保随机化之后的平均步频严格在 60 步/min 至 280 步/min 之间、配速严格在 3 min/km 至 13 min/km 之间、单次运行距离严格 &gt; 1.2km 且 &lt; 1.6km；
    - **全链路动态自洽随机化（`randomize_task_data` / `randomize_task`）**：在定时任务与控制台运行前自动应用轻量 GPS 漂移、配速与步频自然浮动，并同步重算逐点里程、耗时、步数与瞬时速度，确保表头指标与点列汇总完全自洽，模拟真人真实跑步节奏；
    - **任务校验增强**：`task_tools.validate_task` 接入组别刚性规则检测，不满足对应组别距离、配速、步频阈值的任务将直接拦截报错。
  - **定时运行自定义每周运行日与周期调度**：
    - 「定时运行」表单新增每周运行日选择控件（周一至周日独立复选框），并提供「全选」「工作日」「周末」一键快捷切换；
    - 调度引擎（`_next_daily` / `_schedule_step`）严格根据配置的 `days_of_week` 计算下一次触发时刻；若今天属于允许的星期且时间窗口尚未结束，在今天设定的时间范围内随机抽取时刻；若今天不符合或已过，则自动跨日或跨周末平滑顺延至下一个符合的星期几并在其时间范围内随机抽取，杜绝非选定日误跑；
    - 列表视图直观呈现任务运行周期（如 `工作日(一至五) 07:00 ~ 08:00（随机范围）`、`每周一、三、五 ...`、`每天 ...`）；
    - 向下完全兼容旧版定时任务数据（未配置运行日平滑默认作为每天运行处理）。
  - **定时运行时间范围随机触发**：
    - 将定时任务的固定运行时间修改为时间范围（如 `07:00 ~ 08:00`）；
    - 调度器每天自动在设定的时间范围内随机挑选时刻触发，模拟真人自然作息，彻底杜绝固定时间打卡特征；
    - 定时任务列表清晰展示运行时间范围及下一次随机抽取到的具体运行时间点，并向下兼容单点时间配置；
  - **跑步任务表纯手动分组**：
    - 取消任何基于里程或文件名的自动推断，改为完全由用户手动分配任务表组别（男组 / 女组 / 未分组）；
    - 组别配置持久化存储于 `web_data/task_groups.json` 与任务表元数据中；
    - 「跑步任务」列表增加组别徽章，支持一键在男组、女组、未分组间快捷切换，并在详情弹窗中支持手动选择与修改，复制/改名/删除时自动同步分组映射；
  - **定时运行任务表选择男组/女组与组内随机抽表**：
    - 「定时运行」页面的“任务表”配置框直接提供“男组”和“女组”两个选项；
    - 每次定时运行触发（无论是定时调度还是手动“立即运行”），自动从所选组别中动态随机抽取一张任务表并隔离到独占运行目录，彻底避免多次运行轨迹重复；若所选组暂无分配表，给出清晰操作指引；
    - 任务列表中清晰展示当前任务所属组别与最近一次随机抽中的具体表文件名（`last_task_file`）；
  - **测试套件完善**：
    - 新增 `tests/test_task_grouping_schedule.py`，全量覆盖时间范围调度、手动分组体系、定时任务动态抽表与前端页面联动逻辑。

- **2026-11-15**
  - **多账号运行上下文隔离**：新增 `AccountContext`，网页端不再通过 `importlib.reload(main)` 与模块级 `set_args()` 切换账号；每个账号独立持有配置、`YunClient`、`requests.Session` 与 CookieJar，避免并发请求时配置、认证头和 Cookie 交叉污染；
  - **定时任务并发安全**：新增统一的 `SCHEDULE_LOCK`，将定时任务的创建、修改、删除、启停、立即运行、到期触发和持久化纳入同一临界区；状态文件写入增加刷新、`fsync` 与同目录原子替换，并补充同一到期任务并发触发只执行一次的回归测试；
  - **本轮范围说明**：HTTP 请求体与图片 Base64 大小限制暂不调整，待确认实际兼容上限后再处理；
  - **Linux 服务器环境适配**：启动时增加显示环境检测（`DISPLAY` / `WAYLAND_DISPLAY`），在纯终端无图形界面的 Linux 服务器环境下自动跳过浏览器唤起，彻底消除 `xdg-open: not found` 报错刷屏问题；
  - **接口与环境路径修复**：修复 `web_app.py` 中 `/api/map-config` 接口错误引用未定义的 `BASE_DIR` 导致的 `NameError`，修正为项目根目录 `HERE` 并补充服务端接口自动化回归测试；
  - **配置与敏感文件规整**：将本地地图配置 `map_config.json` 与临时技能缓存 `.agents/` 纳入 `.gitignore`，防止本地凭证与临时文件误入库。

- **2026-11-14**
  - **多源地图提供商与自定义图层配置**：
    - 新增「地图配置」控制台页签，支持在 **高德地图 (AMap)**、**百度地图 (Baidu)**、**腾讯地图 (Tencent)** 与 **OpenStreetMap (OSM / Leaflet)** 四大地图提供商之间自由平滑切换；
    - 新增底图图层类型（`map_type`）下拉选择框，根据所选地图商动态联动展示其允许的图层（高德/百度/腾讯/OSM 的标准矢量、卫星遥感影像、卫星路网混合图、极客夜间暗色底图、CartoDB 极简与 OpenTopoMap 等高线地形等），并在路线预览、历史导入与诊断容器中即时生效；
    - 项目配置移除各学号独立的 `map_key` 栏以提升操作一致性，旧版 `config.ini` 中的 `map_key` 自动向下兼容与平滑继承，并提供网络异常时平滑回退为本地离线 Canvas 轨迹视图。

- **2026-11-13**
  - **控制台前端企业级美化 (Enterprise Bento)**：
    - 全面重构控制台视觉与交互系统，采用企业级 Bento 栅格、卡片毛玻璃边框与精致阴影规范；
    - 升级系统终端控制台日志卡片，集成彩色状态指示灯与一键清空日志功能；
    - 导航栏自适应重构：优化弹性换行（Flex-wrap）与高度自适应，彻底解决点击“历史导入 / 运行控制 / 路线预览 / 项目配置”等页签时由于导航栏高度不足导致的标题与内容遮挡问题；
  - **浅色与深色主题切换 (Light / Dark Mode)**：
    - 新增前台明暗主题切换按钮，支持根据偏好一键切换浅色/深色主题并持久化至 `localStorage`；
    - 适配原生 `meta[name="color-scheme"]`，注入 FOUC 防闪烁首屏机制，杜绝页面刷新时的白屏/黑屏瞬时闪烁；
  - **历史脚本解耦与孤儿文件清理**：
    - 将 `web.py` 与 `web_app.py` 共享的路线检索、底图配置读写、配置脱敏等公用函数沉淀为独立的服务层模块 `web_shared.py`；
    - 安全清理删除冗余的历史单文件控制台 `web.py`；全面审查并删除无依赖关系的孤儿文件 `core/yun_face_rules.py`；
  - **网络传输与 502/超时状态保护**：
    - 增强分段断点防作弊上传（`splitPointCheating`）网络超时与 502 异常处理，提供明确的“请求结果可能未定、勿盲目重发”保护提示与最后已确认断点记录，防止里程异常重叠；
  - **自动化测试配套**：
    - 新增 `tests/test_web_shared.py`、`tests/test_theme_toggle_ui.py` 与 `tests/test_map_config.py`，全量测试套件稳定运行通过。

- **2026-10-28**
  - `config.ini` 的 `app_edition` 由 `3.6.6` 更新为 `3.6.7`；
  - 「定时运行」改为跟随左侧学号栏：列表只显示当前学号的定时任务，切换学号即切换，新建/修改也直接使用当前学号；
  - 重写 README（本文件），按当前控制台的实际功能整理，替代上游原版说明。

## 来源与致谢

本项目的请求协议、加密封装、人脸取景/质量门等规则源自 [yunForNewVersion](https://github.com/Zirconium233/yunForNewVersion) 项目；本仓库在其基础上增加了本地网页控制台、按学号定时任务、任务表工具与工程化整理，`core/rules.py` 保留上游规则原文副本以保证行为一致。

## License

[MIT](LICENSE) © 2026 SuYunHan
