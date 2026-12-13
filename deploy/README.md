# Ubuntu 22.04 systemd daemon

这个服务运行 `web_app.py`，启动 Flask JSON API 和内置定时任务调度器。保持单进程运行，定时任务由该进程统一调度。

假设项目部署在 `/opt/yunForNewVersion`，运行用户是 `ubuntu`：

```bash
cd /opt/yunForNewVersion
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
sudo bash deploy/install_systemd.sh /opt/yunForNewVersion
```

常用管理命令：

```bash
sudo systemctl status yunfornewversion-web.service
sudo systemctl restart yunfornewversion-web.service
sudo systemctl stop yunfornewversion-web.service
sudo journalctl -u yunfornewversion-web.service -f
```

## 通过 HTTPS 远程访问

下方是单管理员部署。多人按学号分权时，请先阅读 [控制台认证与升级](../docs/CONSOLE_AUTH.md)，启用操作员文件，并按该文档调整反向代理的认证头。

API 只允许监听回环地址，默认是 `127.0.0.1:8765`。远程访问时，把 [nginx-console.conf](nginx-console.conf) 纳入独立 HTTPS 站点；它对页面、静态资源和 API 都要求 Basic Auth，不把代理认证凭据传给 Flask。不要把 8765 端口直接发布，也不要把这个片段放入明文 HTTP 站点。生产环境用页面同源 API（`YUN_API_BASE_URL` 为 `''`）。

控制台新建学号只使用随仓库提供的 [空白账号模板](account-config.example.ini)，不会继承主项目的账号或密钥。新建后请为对应学号单独填写学校、账号和部署所需参数。

先安装提供 `htpasswd` 的 `apache2-utils`，首次创建密码文件并安装配置片段（以下示例使用 Ubuntu 的 Nginx worker 组 `www-data`）：

```bash
sudo htpasswd -cB /etc/nginx/yun-console.htpasswd console-admin
sudo chown root:www-data /etc/nginx/yun-console.htpasswd
sudo chmod 0640 /etc/nginx/yun-console.htpasswd
sudo install -m 0644 deploy/nginx-console.conf /etc/nginx/snippets/yun-console.conf
```

以后更新账号时使用 `htpasswd -B`，不要再次用 `-c` 覆盖现有密码文件。在已有证书的 HTTPS `server { ... }` 块内删除旧的 `root`、`index` 和未鉴权的控制台转发规则，替换成：

```nginx
include /etc/nginx/snippets/yun-console.conf;
```

执行 `sudo nginx -t && sudo systemctl reload nginx`；检查失败则不重载，先修正配置。验证时请把下方地址换成自己的 HTTPS 站点：未认证访问页面和 API 均应返回 `401`，输入正确密码后 API 应返回 `200`。

```bash
curl -sS -o /dev/null -w '%{http_code}\n' https://console.example.com/
curl -sS -o /dev/null -w '%{http_code}\n' https://console.example.com/api/students
curl -sS -u console-admin -o /dev/null -w '%{http_code}\n' https://console.example.com/api/students
```

自定义 Python 或运行用户：

```bash
sudo PYTHON_BIN=/opt/yunForNewVersion/.venv/bin/python RUN_USER=yunrun RUN_GROUP=yunrun \
  bash deploy/install_systemd.sh /opt/yunForNewVersion
```

服务会自动重启，默认等待 5 秒；运行输出由 journald 管理，网页里的任务日志按天写在项目的 `web_data/runs/<年-月>/<年-月-日>.json`。
