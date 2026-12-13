# -*- coding: utf-8 -*-
"""账号密码登录（学校业务服务的 /login/<route> 路线）。

A 阶段修订（评审 2.1.3/2.1.5、§3-A.2/A.4）：
- Login.main(conf_path) 贯穿调用方实际使用的配置路径：读取、写回都用它，
  不再硬编码 './config.ini'；缺省（独立运行）按项目根解析。
- 头部/签名/信封/解码统一走 yun_http（固定 cipherKey 信封为登录路线既有形态，保留）。
- 失败返回 None（不再进程内 exit()），由调用方决定；输出对 token 等脱敏。
- 静态样本只证明客户端形态，不证明服务端仍接受固定 cipherKey 或本仓库密钥值（未线上验证）。
"""
import configparser
from getpass import getpass
import json
import os
import random
import sys
import time
from dataclasses import replace

# 允许 `python tools/Login.py`（历史用法）与 `from tools.Login import Login` 两种入口
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import yun_http
from config_store import edit_config, existing_key, login_password, runtime_config
import requests
from yun_http import (
    BusinessException,
    DecodeException,
    HttpStatusException,
    YunClient,
    join_url,
    mask_secret,
)

try:  # 作为包导入时
    from .getUrl_Id import getschool_Url_Id, DEFAULT_CONF
except ImportError:  # 在 tools/ 目录下直接运行时
    from getUrl_Id import getschool_Url_Id, DEFAULT_CONF


class Login():

    def main(conf_path=None, transport=None, device_name=None, sys_edition=None,
             sys_version=None, *, interactive=True):
        """登录并返回 (token, DeviceId, DeviceName, uuid, sys_edition)。

        可选身份覆盖（给 main.py 的自动 token 续期用，语义与配置一致）：
          配置里写死了 → 用配置值；未写死但传了覆盖值 → 用覆盖值；都没有 → 交互询问。
        覆盖值只影响本次请求，不写回配置（"上次用过的身份"由调用方记住）。
        """
        path = conf_path or DEFAULT_CONF
        if os.path.abspath(path) == DEFAULT_CONF:
            path = runtime_config(path)
        if not os.path.exists(path):
            print(f"配置文件不存在: {path}")
            return None

        conf = configparser.ConfigParser()
        conf.read(path, encoding='utf-8')

        username = conf.get("Login", "username", fallback="").strip()
        password = login_password(conf)
        schoolName = conf.get("Yun", "school_name", fallback="").strip()
        if interactive:
            username = username or input("未找到用户名，请输入用户名：").strip()
            password = password or getpass("未找到密码，请输入密码：")
            schoolName = schoolName or input("未找到学校名称，请输入学校名称：").strip()
        if not (username and password and schoolName):
            print("登录配置不完整，请检查 username / password / school_name")
            return None
        if not conf.has_option("Yun", "school_id"):
            conf.set("Yun", "school_id", "100")
        iniDeviceId = conf.get('User', 'device_id')
        iniDeviceName = conf.get('User', 'device_name')
        iniuuid = conf.get('User', 'uuid')
        iniSysedition = conf.get('User', 'sys_edition')
        conf.set("Yun", "school_name", schoolName)
        # 目录查询是非必需步骤：通过账号配置的出口节点/覆写代理查询，避免泄漏本机 IP；
        # 查询失败或返回空时，沿用配置里已有的 school_host/school_id。
        login_proxy = yun_http.profile_from_conf(conf).proxy
        try:
            url, scId = getschool_Url_Id(
                schoolName, conf_path=path, transport=transport, proxy=login_proxy
            )
        except (HttpStatusException, DecodeException, BusinessException, requests.RequestException) as e:
            print(f"学校目录查询失败（{e}），尝试沿用配置中的学校地址继续登录")
            url, scId = None, None
        if url and scId:
            conf.set('Yun', 'school_host', url)
            conf.set('Yun', 'school_id', str(scId))
        else:
            fallback_host = conf.get('Yun', 'school_host', fallback='')
            fallback_id = conf.get('Yun', 'school_id', fallback='')
            if not fallback_host or not fallback_id:
                print("学校目录不可用，且配置中没有可用的 school_host/school_id："
                      "请先用 tools/getUrl_Id.py 查询并确认学校地址，勿猜端口或套用其他学校")
                return None
            print(f"本次未更新学校地址，沿用配置：{schoolName} "
                  f"(school_id={fallback_id}, school_host={fallback_host})")
        schoolid = conf.get('Yun', 'school_id')
        schoolHost = conf.get('Yun', 'school_host')

        # 不同学校不同，例如 appLoginHGD appLoginCHZU appLogin
        school_login_url = conf.get('Yun', "school_login_url")
        login_url = join_url(schoolHost, '/login/' + school_login_url)

        # 如果部分配置为空则随机生成
        if iniDeviceId != '':
            DeviceId = iniDeviceId
        else:
            DeviceId = str(random.randint(1000000000000000, 9999999999999999))
            conf.set('User', 'device_id', DeviceId)
        uuid = iniuuid if iniuuid != '' else DeviceId

        if iniDeviceName != '':
            DeviceName = iniDeviceName
        elif str(device_name or '').strip():
            # 自动续期路径：用上次实际用过的身份，不做交互输入
            DeviceName = str(device_name).strip()
            print(f"DeviceName 未在配置中写死，沿用上次使用值：{DeviceName}")
        else:
            print('DeviceName为空 请输入希望使用的设备名\n留空则使用默认名')
            DeviceName = (input() if interactive else '') or 'Xiaomi'

        if iniSysedition != '':
            sys_edition = iniSysedition
        elif str(sys_version or '').strip():
            # sys_version 优先于 sys_edition（与 yun_http 头部语义一致）
            sys_edition = str(sys_version).strip()
            print(f"Sys_edition 未在配置中写死，沿用上次使用值：{sys_edition}")
        elif str(sys_edition or '').strip():
            sys_edition = str(sys_edition).strip()
            print(f"Sys_edition 未在配置中写死，沿用上次使用值：{sys_edition}")
        else:
            print('Sys_edition为空 请输入希望使用的系统版本\n留空则使用14')
            sys_edition = (input() if interactive else '') or '14'

        body = json.dumps({
            "password": password,
            "schoolId": schoolid,
            "userName": username,
            "type": "1",
        }, ensure_ascii=False)

        profile = yun_http.profile_from_conf(conf)
        # 评审 P2：登录请求的身份字段必须与实际使用的设备配置一致——
        # deviceId 用本次真正写回/沿用的 DeviceId（而不是配置里的旧 uuid），
        # sysVersion 反映本次实际输入的 sys_edition。
        login_sys_version = conf.get("User", "sys_version", fallback="") or sys_edition
        profile = replace(profile, token="", device_id=DeviceId,
                          device_name=DeviceName, sys_version=login_sys_version)
        client = YunClient(profile, base_url=schoolHost, transport=transport)
        try:
            result = client.post_json("/login/" + school_login_url, body,
                                      absolute_url=login_url, fixed_envelope=True)
        except HttpStatusException as e:
            # 登录失败不跨服务器重放密码（评审 §3-C），报告后交由调用方决定
            if isinstance(e, yun_http.TransportOutcomeUnknown):
                if isinstance(e.__cause__, requests.ConnectTimeout):
                    raise e.__cause__ from None
                print("登录传输结果未知，未重试")
            else:
                print(f"登录请求失败: HTTP {e.status}")
            return None
        except DecodeException as e:
            print(f"登录响应无法解码: {e}")
            return None

        if result.get('code') != 200 or 'data' not in result:
            print("登录失败：服务端未接受凭据")
            return None
        token = (result.get('data') or {}).get('token')
        if not token:
            print("登录响应缺少 token")
            return None

        # Never change credentials, directory metadata or device IDs on rejection.
        if (url and scId) or not iniDeviceId:
            with edit_config(path) as stored:
                if url and scId:
                    for key in ("school_id", "school_host", "school_name"):
                        stored["Yun"][existing_key(stored, "Yun", key)] = conf["Yun"][key]
                if not iniDeviceId:
                    stored["User"][existing_key(stored, "User", "device_id")] = DeviceId
        print("登录成功，本次登录获得的token为：" + mask_secret(token)
              + "  本次使用的uuid为：" + mask_secret(uuid))
        print("!请注意! 使用脚本登录后会导致手机客户端登录失效\n请尽量减少手机登录次数，避免被识别为多设备登录代跑")
        return token, DeviceId, DeviceName, uuid, sys_edition
